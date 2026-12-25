use crate::{
    canonical::digest,
    state::field,
    view::{reviewers, select},
    workspace, Result,
};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{collections::BTreeSet, path::Path};

pub fn hash(data: impl AsRef<[u8]>) -> String {
    format!("{:x}", Sha256::digest(data))
}
pub fn git(args: &[&str]) -> Result<String> {
    workspace::git(Path::new("."), args)
}

pub fn origin_hash() -> Result<String> {
    let url = |args: &[&str]| git(args).map_err(|_| "git remote failed; verify remote state");
    let push = url(&["remote", "get-url", "--push", "--all", "origin"])?;
    let origin = push.trim();
    if origin.is_empty()
        || origin.contains('\n')
        || origin != url(&["remote", "get-url", "origin"])?.trim()
    {
        return Err("publication requires a single matching fetch and push URL".into());
    }
    Ok(hash(origin))
}
pub fn plan(s: &Value) -> Result<Value> {
    if !matches!(s["forge"].as_str(), Some("github" | "gitlab")) {
        return Err("unsupported forge".into());
    }
    let mut p = select(s, "forge branch base");
    p["labels"] = s["config"].get("labels").cloned().unwrap_or(json!([]));
    p["origin_hash"] = json!(origin_hash()?);
    p["message"] = json!(field(&s["config"], "message")?);
    Ok(p)
}

pub fn sealed_plan(s: &Value) -> Result<Value> {
    if s["config"]["auto_publish"] == true {
        let mut p = plan(s)?;
        p["mode"] = json!("auto");
        Ok(p)
    } else {
        let mut p = select(s, "forge branch base");
        p["mode"] = json!("operator");
        p["labels"] = s["config"].get("labels").cloned().unwrap_or(json!([]));
        Ok(p)
    }
}

pub fn changed(base: &str, patterns: &[String]) -> Result<BTreeSet<String>> {
    let mut paths = BTreeSet::new();
    for mut args in [
        vec![
            "diff",
            "--no-ext-diff",
            "--no-renames",
            "--name-only",
            "-z",
            base,
            "--",
        ],
        vec!["ls-files", "-z", "--others", "--exclude-standard", "--"],
    ] {
        args.extend(patterns.iter().map(String::as_str));
        paths.extend(
            git(&args)?
                .split('\0')
                .filter(|v| !v.is_empty())
                .map(String::from),
        );
    }
    Ok(paths)
}

pub fn files(s: &Value) -> Result<Value> {
    let mut paths = changed(field(s, "diff_base")?, &[])?;
    paths.retain(|p| {
        ![".agents/deliver", ".agents/worktrees", ".claude/worktrees"]
            .iter()
            .any(|d| Path::new(p).starts_with(d))
    });
    Ok(json!(paths))
}

fn drift(s: &Value, now: &Value) -> Result<Option<&'static str>> {
    let before = &s["before"];
    if ["head", "index"].iter().any(|k| before[*k] != now[*k]) {
        return Ok(Some("HEAD_or_index_changed"));
    }
    let old = before["files"].as_object().ok_or("invalid_state")?;
    let new = now["files"].as_object().ok_or("invalid_state")?;
    for path in old
        .keys()
        .chain(new.keys())
        .filter(|p| old.get(*p) != new.get(*p))
    {
        let scoped = ["product", "tests", "specs", "contracts"]
            .iter()
            .filter_map(|k| s["config"][*k].as_array())
            .flatten()
            .filter_map(Value::as_str)
            .any(|p| path == p || path.starts_with(&format!("{p}/")));
        if !scoped
            || [old, new].iter().any(|map| {
                map.get(path)
                    .and_then(Value::as_str)
                    .is_some_and(|v| v.starts_with("link:"))
            })
        {
            return Ok(Some("outside_scope"));
        }
    }
    Ok(None)
}

pub fn entries(cfg: &Value) -> Result<Vec<Value>> {
    let mut entries: Vec<_> = ["build", "test", "coverage"]
        .into_iter()
        .filter_map(|id| {
            cfg.get(id)
                .map(|a| json!({"id":id,"argv":a,"required":true}))
        })
        .collect();
    if let Some(extra) = cfg.get("local_checks") {
        entries.extend_from_slice(extra.as_array().ok_or("invalid_local_checks")?);
    }
    Ok(entries)
}
pub fn checks(s: &Value) -> Result<Vec<Value>> {
    let cfg = &s["config"];
    let entries = entries(cfg)?;
    if (s.get("local_checks").is_some()
        || cfg["local_checks"]
            .as_array()
            .is_some_and(|a| !a.is_empty()))
        && s["local_checks"] != json!(entries)
    {
        return Err("unconfirmed_local_checks".into());
    }
    Ok(entries)
}

pub fn artifacts(record: &Value) -> bool {
    for (name, key) in [("log", "sha256"), ("report", "report_sha256")] {
        if name == "report" && record[name].is_null() && record[key].is_null() {
            continue;
        }
        let Some(path) = record[name].as_str().and_then(workspace::safe) else {
            return false;
        };
        if !workspace::read_regular(&path).is_ok_and(|bytes| record[key] == hash(bytes)) {
            return false;
        }
    }
    true
}

pub fn blockers(s: &Value) -> Result<Vec<String>> {
    if s["step"] != "gate_b" {
        return Ok(vec!["not_at_gate_b".into()]);
    }
    let mut errors = Vec::<String>::new();
    let now = match workspace::inspect(s) {
        Ok(v) => v,
        Err(e) if e == "main_confirmation_required" => return Ok(vec![e]),
        Err(_) => return Ok(vec!["workspace_unavailable".into()]),
    };
    let Ok(binding) = workspace::evidence(s, &now) else {
        return Ok(vec!["workspace_unavailable".into()]);
    };
    if now != s["before"] {
        errors.push("stale_snapshot".into());
        if let Some(code) = drift(s, &now)? {
            errors.push(code.into());
        }
    }
    if ["snapshot", "contract_hash", "spec_hash"]
        .iter()
        .any(|k| s[*k] != binding[*k])
    {
        errors.push("stale_binding".into());
        if s["route"] == "light" && s["spec_hash"] != binding["spec_hash"] {
            errors.push("new_intake_required".into());
        }
    }
    let mut rows = s["journal"]
        .as_array()
        .ok_or("invalid_journal")?
        .iter()
        .rev()
        .filter(|v| v["type"] != "main_baseline");
    let (Some(last), Some(prior)) = (rows.next(), rows.next().filter(|v| v["revision"] != 0))
    else {
        errors.push("missing_review".into());
        return Ok(errors);
    };
    for (row, kind) in [(prior, "green"), (last, "review")] {
        if row["type"] != kind
            || row["source"] != "engine"
            || binding
                .as_object()
                .unwrap()
                .iter()
                .any(|(k, v)| row["evidence"][k] != *v)
        {
            errors.push(format!("stale_{kind}"));
        }
    }
    let r = &last["evidence"];
    let green = &prior["evidence"];
    if r["reviewers"] != json!(reviewers("review", s["class"] == "major"))
        || r["verdict"] != "NO_OBJECTIONS"
        || r["reports_hash"].as_str().is_none_or(str::is_empty)
        || !r["issues"].is_array()
        || r["review_hash"]
            != digest(&select(
                r,
                "reviewers reports_hash verdict issues deviations",
            ))
    {
        errors.push("missing_review".into());
    }
    if let Ok(p) = sealed_plan(s) {
        if r["plan_hash"] != digest(&p) {
            errors.push("stale_publication_plan".into());
        }
        match files(s) {
            Ok(paths) if r["changed_files"] != paths => errors.push("stale_changed_files".into()),
            Err(_) => errors.push("plan_or_diff_unavailable".into()),
            _ => (),
        }
    } else {
        errors.push("plan_or_diff_unavailable".into());
    }
    let records = &green["checks"];
    if green["passed"] != true || r["green_hash"] != digest(green) || records != &s["last_checks"] {
        errors.push("invalid_green".into());
    }
    for item in checks(s)? {
        let id = field(&item, "id")?;
        let check = &records[id];
        if item["required"] == true {
            if check["reason"] != "passed" || check["exit"] != 0 {
                errors.push(format!("missing_check:{id}"));
            } else if !artifacts(check) {
                errors.push(format!("invalid_artifact:{id}"));
            }
        }
    }
    if s["spec_order"] == "tests-first" {
        let red = &s["red_evidence"];
        if !artifacts(red)
            || red["reason"] != "expected_failure"
            || ["test_id", "test_hash", "test_sha256", "test_path"]
                .iter()
                .any(|k| {
                    red[*k].as_str().is_none_or(str::is_empty) || red[*k] != records["test"][*k]
                })
        {
            errors.push("invalid_red".into());
        }
    }
    Ok(errors)
}
