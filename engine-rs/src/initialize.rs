//! Commit revision zero before publishing its derived progress and metric files.
use crate::{
    budget,
    canonical::digest,
    gate::{git, hash},
    migration::Legacy,
    state::{self, field},
    storage::{atomic, uuid4},
    view, workspace, Result,
};

use serde_json::{json, Value};
use std::{
    env,
    fs::{self, OpenOptions},
    io::Write,
    os::unix::fs::OpenOptionsExt,
    path::{Path, PathBuf},
};

fn pending(path: &Path) -> PathBuf {
    path.with_extension("init-pending")
}

fn finish(s: &Value, path: &Path) -> Result<()> {
    crate::projection::project(s)?;
    fs::remove_file(pending(path)).map_err(|e| e.to_string())
}

// Only repair an interrupted initial projection. Never replay a transition,
// overwrite a later revision, or turn a repeated init into a new flow.
pub fn recover(path: &Path, req: &Value) -> Result<()> {
    let Ok(bytes) = workspace::read_regular(&pending(path)) else {
        return Ok(());
    };
    let Ok(s) = state::load(req["shadow"] == true) else {
        return Ok(());
    };
    if s["revision"] == 0
        && s["journal"][0]["type"] == req["command"]
        && s["journal"][0]["request"] == digest(req)
        && serde_json::from_slice::<Value>(&bytes).ok() == Some(json!({"checksum":digest(&s)}))
    {
        finish(&s, path)?;
    }
    Ok(())
}

fn initial_step(s: &mut Value) -> Result<()> {
    let route = field(s, "route")?;
    let step = match route {
        "light" if s["spec_order"] == "tests-first" => "red",
        "light" => "implement",
        "spec" => "spec",
        "prototype-first" => "spike",
        "contract-first" => "contract",
        _ => return Err("invalid_route".into()),
    };
    let gate = |active| if active { "pending" } else { "skipped" };
    s["gates"] = json!({"gate_a":gate(route!="light"),"gate_b":"pending","gate_spike":gate(route=="prototype-first"),"gate_contract":gate(route=="contract-first")});
    s["step"] = json!(step);

    s["cycles"] = json!({"spec_review":0,"green_loop":0,"code_review":0});
    s["approvals"] = json!({});
    Ok(())
}

fn snapshot(s: &mut Value, shadow: bool, migrating: bool) -> Result<Vec<u8>> {
    let mut keys = vec![];
    let root = env::current_dir().map_err(|_| "workspace_unavailable")?;
    let before = workspace::initial(&root, (!shadow).then_some(&mut keys))?;
    if !migrating
        && !git(&[
            "status",
            "--porcelain",
            "--untracked-files=all",
            "--",
            ".",
            ":(exclude).agents/deliver",
            ":(exclude).agents/worktrees",
            ":(exclude).claude/worktrees",
        ])?
        .is_empty()
    {
        return Err("clean_initial_worktree_required".into());
    }
    s["main_before"] =
        workspace::initial(Path::new(field(s, "main")?), (!shadow).then_some(&mut keys))?;
    let evidence = workspace::evidence(s, &before)?;
    for k in ["snapshot", "spec_hash", "contract_hash"] {
        s[k] = evidence[k].clone()
    }
    s["initial_files"] = if s["route"] == "prototype-first" {
        before["files"].clone()
    } else {
        json!({})
    };
    s["before"] = before;
    Ok(keys)
}

pub fn create(
    mut s: Value,
    req: &Value,
    needs_approval: bool,
    path: &Path,
    root: &Path,
    compact: bool,
    legacy: Option<&Legacy>,
) -> Result<Value> {
    let shadow = req["shadow"] == true;
    s.as_object_mut()
        .unwrap()
        .extend(workspace::identity()?.as_object().unwrap().clone());
    if s["base"] == s["branch"] {
        return Err("invalid_base".into());
    }
    if s["route"] == "light" {
        for spec in s["config"]["specs"].as_array().unwrap() {
            if !workspace::safe_relative(spec.as_str().unwrap())?.is_file() {
                return Err("confirmed_plan_required".into());
            }
        }
    }
    if needs_approval && !shadow {
        return Err(
            "profile_approval_required: review deliver-engine profile --config ... --approve"
                .into(),
        );
    }
    initial_step(&mut s)?;
    let keys = snapshot(&mut s, shadow, legacy.is_some())?;
    if let Some(old) = legacy {
        old.apply(&mut s, req)?;
    }
    s["flow_id"] = json!(uuid4()?);
    s["version"] = json!(2);
    s["plugin_version"] = json!(env!("CARGO_PKG_VERSION"));
    s["mode"] = json!(if shadow { "shadow" } else { "enforce" });
    s["host"] = req["host"].clone();
    s["data_class"] = req["data_class"].clone();
    budget::bind(&mut s, &budget::session(req))?;
    if s["config"]["auto_labels"] == true {
        s["explicit_labels"] = s["config"].get("labels").cloned().unwrap_or(json!([]))
    }
    s["revision"] = json!(0);
    let at = crate::projection::now();
    let kind = &req["command"];
    s["journal"] = json!([{"event_id":kind,"request":digest(req),"type":kind,"step":kind,"next_step":s["step"],"revision":0,"source":"engine","outcome":"accepted","reason":"ok","at":at}]);
    s["delivery_status"] = json!("in_progress");
    if !shadow {
        fs::create_dir_all(workspace::safe_relative(".agents/deliver/reports")?)
            .map_err(|e| e.to_string())?;
        if !keys.is_empty() {
            if let Ok(mut f) = OpenOptions::new()
                .write(true)
                .create_new(true)
                .mode(0o600)
                .open(".agents/deliver/fingerprints.bin")
            {
                if f.write_all(&keys).is_ok() {
                    s["fingerprint_cache"] = json!(hash(&keys))
                }
            }
        }
    }
    let status = if s["config"].get("task_budget").is_some() {
        let mut sample = None;
        let status = budget::evaluate(&s, &mut sample)?;
        if let Some(value) = sample {
            s["budget_sample"] = value
        }
        Some(status)
    } else {
        None
    };
    state::validate(&s)?;
    let checksum = digest(&s);
    atomic(&pending(path), &json!({"checksum":checksum}))?;
    s["checksum"] = json!(checksum);
    // External v1 tools may not take engine.lock. Check both documents after
    // syncing the staged v2 file, immediately before committing it.
    if let Some(old) = legacy {
        super::storage::atomic_checked(path, &s, || old.verify(path))?;
    } else {
        super::storage::create_state(path, &s)?;
    }
    s.as_object_mut().unwrap().remove("checksum");
    finish(&s, path)?;
    view::project(&s, root, compact, status)
}
