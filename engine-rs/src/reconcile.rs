//! GitHub reconciliation under a caller-owned lock. Never publish or replace pending work.
use crate::{
    budget,
    canonical::digest,
    ci, context, event, gate, guidance, projection,
    state::{self, field},
    storage, view, workspace, Result,
};
use serde_json::{json, Value};
use std::path::Path;

fn matches_proof(e: &Value, proof: &Value) -> bool {
    proof.as_object().unwrap().iter().all(|(k, v)| e[k] == *v)
}

fn history(s: &Value) -> Result<(&Value, bool, Option<&Value>)> {
    let rows = s["journal"].as_array().unwrap();
    let mut history = rows.iter().rev().filter(|r| r["type"] != "main_baseline");
    let mut only_ci = true;
    let published = history
        .find(|row| {
            if row["type"] == "published" {
                return true;
            }
            if !matches!(row["type"].as_str(), Some("ci" | "sync_ci" | "fix_ci")) {
                only_ci = false
            }
            false
        })
        .ok_or("unverified_publication_history")?;
    let e = &published["evidence"];
    if e["pushed_sha"] != s["pushed_sha"]
        || !(e["mr_id"] == s["mr_id"]
            || e["mr_id"]
                .as_u64()
                .is_some_and(|id| s["mr_id"].as_str() == Some(id.to_string().as_str())))
    {
        return Err("unverified_publication_history".into());
    }
    Ok((e, only_ci, history.next()))
}

// Unlike reconcile, resume samples only once and keeps a pending gate's revision.
pub fn resume(s: &mut Value) -> Result<()> {
    history(s)?;
    let mut observed = ci::observe(s)?;
    observed["sha"] = s["pushed_sha"].clone();
    ci::outcome(s, &observed)?;
    refresh(s, &observed)
}

fn refresh(s: &mut Value, observed: &Value) -> Result<()> {
    let prior = field(s, "step")?.to_owned();
    let (e, only_ci, approval) = history(s)?;
    if prior.starts_with("gate_") || prior == "publish" {
        s["previous_ci"] = observed.clone();
        return Ok(());
    }
    let now = workspace::initial(
        &std::env::current_dir().map_err(|_| "workspace_unavailable")?,
        None,
    )?;
    let proof = workspace::evidence(s, &now)?;
    let untouched =
        only_ci && now == s["before"] && now["head"] == s["pushed_sha"] && matches_proof(e, &proof);
    let status = field(observed, "status")?;
    let next = if status == "success" { "done" } else { "ci" };
    if matches!(prior.as_str(), "ci" | "done") {
        if !untouched {
            return Err("published_worktree_changed".into());
        }
        s["step"] = json!(next);
        s["ci_status"] = json!(status);
        if let Some(k) = observed.get("failure_kind") {
            s["failure_kind"] = k.clone()
        } else {
            s.as_object_mut().unwrap().remove("failure_kind");
        }
    } else if untouched && matches!(status, "success" | "running" | "pending") {
        let reason = "publication_approval_history_mismatch";
        let approval = approval.ok_or(reason)?;
        if approval["step"] != "gate_b"
            || approval["type"] != "approve"
            || approval["evidence"]["flow_id"] != s["flow_id"]
            || !matches_proof(&approval["evidence"], &proof)
        {
            return Err(reason.into());
        }
        // A malformed flow must not panic and interrupt a repository scan.
        if !s["gates"].is_object() || !s["approvals"].is_object() {
            return Err("invalid_gate_state".into());
        }
        s["gates"]["gate_b"] = json!("approved");
        s["approvals"]["gate_b"] =
            view::select(s, "snapshot spec_hash contract_hash diff_base flow_id");
        s["step"] = json!(next);
        s["ci_status"] = json!(status);
        for key in ["owners", "reason", "failure_kind", "previous_ci"] {
            s.as_object_mut().unwrap().remove(key);
        }
    } else {
        s["previous_ci"] = observed.clone()
    }
    let rows = s["journal"].as_array().unwrap();
    let last = rows.last().unwrap();
    if last["type"] == "sync_ci" && last["evidence"] == *observed && s["step"] == prior {
        return Ok(());
    }
    let rev = rows.len();
    let row = json!({
        "event_id": format!("sync-ci-{}", s["revision"]),
        "request": digest(observed), "type": "sync_ci",
        "step": prior, "next_step": s["step"], "revision": rev,
        "source": "engine", "outcome": "accepted", "reason": status,
        "at": projection::now(), "evidence": observed,
    });
    s["journal"].as_array_mut().unwrap().push(row);
    s["revision"] = json!(rev);
    Ok(())
}

fn check_budget(s: &Value, note: &mut Option<Value>) -> Result<()> {
    if s["config"].get("task_budget").is_some() {
        let report = budget::report(s)?;
        if report["paused"] == true {
            *note = Some(guidance::pause(&report));
            return Err(
                "task_budget_paused: inspect next, refresh usage, extend-budget or abort".into(),
            );
        }
    }
    Ok(())
}

pub fn run(shadow: bool, dry: bool, note: &mut Option<Value>) -> Result<Value> {
    if shadow {
        return Err("shadow_reconciliation_forbidden".into());
    }
    if !Path::new(".agents/deliver/engine.lock").is_file() {
        return Err("missing_flow_lock".into());
    }
    let _lock = storage::lock()?;
    let s = state::load(false)?;
    if !eligible(&s)? {
        return Err("no_reconcilable_github_publication".into());
    }
    sync(s, Mode::from_dry_run(dry), note)
}

pub fn legacy(s: &Value) -> bool {
    !matches!(&s["legacy_step"], Value::Null | Value::Bool(false))
        && s["legacy_step"] != 0
        && s["legacy_step"] != ""
}

pub fn eligible(s: &Value) -> Result<bool> {
    if s.get("publication").is_some_and(|v| !v.is_object()) {
        return Err("invalid_publication".into());
    }
    Ok(s["mode"] == "enforce"
        && s["forge"] == "github"
        && !legacy(s)
        && !matches!(field(s, "step")?, "aborted" | "publish")
        && s["publication"]["intent"].is_null()
        && !s["pushed_sha"].is_null()
        && !s["mr_id"].is_null())
}

#[derive(Clone, Copy, PartialEq)]
pub enum Mode {
    Apply,
    Preview,
    Probe,
}
impl Mode {
    pub fn from_dry_run(dry: bool) -> Self {
        if dry {
            Self::Preview
        } else {
            Self::Apply
        }
    }
}

pub fn sync(mut s: Value, mode: Mode, note: &mut Option<Value>) -> Result<Value> {
    let dry = mode != Mode::Apply;
    let path = Path::new(".agents/deliver/state.json");
    if let Some(binding) = s["publication"].get("binding") {
        if binding
            .as_array()
            .and_then(|b| b.last())
            .and_then(Value::as_str)
            != Some(&gate::origin_hash()?)
        {
            return Err("publication_origin_changed".into());
        }
    }
    if dry {
        check_budget(&s, note)?
    } else {
        context::require_budget(&mut s, path, note)?
    }
    let original = s.clone();
    let mut observed = ci::observe(&s)?;
    if mode != Mode::Probe && observed.get("candidate").is_some() {
        std::thread::sleep(std::time::Duration::from_secs(15));
        check_budget(&s, note)?;
        let mut sample = s.clone();
        sample["journal"]
            .as_array_mut()
            .unwrap()
            .push(json!({"evidence":observed}));
        observed = ci::observe(&sample)?;
        if observed.get("candidate").is_some() {
            return Err("ci_still_settling".into());
        }
    }
    if observed.get("pr_status").is_none() {
        return Err("missing_pr_status".into());
    }
    let verify = || {
        if state::load(false)? == original {
            Ok(())
        } else {
            Err("flow_changed_during_reconciliation".to_string())
        }
    };
    verify()?;
    observed["sha"] = s["pushed_sha"].clone();
    ci::outcome(&mut s, &observed)?;
    // A watchdog scan never waits for a second observation or advances a candidate.
    let candidate = observed.get("candidate").is_some();
    if !candidate {
        refresh(&mut s, &observed)?;
    }
    s["delivery_status"] = json!(event::status(&s));
    let changed = s != original;
    let discrepancy = ["pr_status", "ci_status", "step"]
        .iter()
        .any(|k| s[*k] != original[*k])
        || (!candidate && observed["status"] != original["ci_status"])
        || (candidate && original["ci_status"] != "success")
        || (s["pr_status"] == "merged" && s["delivery_status"] != "completed");
    if !dry {
        if changed {
            state::validate(&s)?;
            s["checksum"] = json!(digest(&s));
            storage::atomic_checked(path, &s, verify)?;
            s.as_object_mut().unwrap().remove("checksum");
        }
        projection::project(&s)?;
    }
    let mut out = json!({"changed":changed,"discrepancy":discrepancy,"dry_run":dry,"remote_ci":if candidate {json!("confirming")} else {observed["status"].clone()}});
    for k in [
        "flow_id",
        "branch",
        "mr_id",
        "revision",
        "step",
        "pushed_sha",
        "ci_status",
        "pr_status",
        "merged_at",
        "delivery_status",
    ] {
        out[k] = s[k].clone()
    }
    for k in ["run_ids", "superseded_run_ids"] {
        out[k] = observed.get(k).cloned().unwrap_or(json!([]))
    }
    if s["step"] == "ci" && observed.get("missing_checks").is_some() {
        out["missing_checks"] = observed["missing_checks"].clone();
        guidance::clean(&mut out["missing_checks"]);
        out["diagnostic"] = guidance::current(&s, &[]).ok_or("missing_ci_diagnostic")?;
    }
    Ok(out)
}
