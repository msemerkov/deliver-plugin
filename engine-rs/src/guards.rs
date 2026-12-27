//! Validate the working tree and the approvals bound to it. Never publish.
use crate::{
    budget, gate, guidance,
    state::{self, field},
    view, workspace, Result,
};
use serde_json::{json, Value};
use std::{collections::BTreeSet, os::fd::AsRawFd, path::Path};

pub fn changes<'a>(old: &'a Value, new: &'a Value) -> Result<BTreeSet<&'a str>> {
    let old = old.as_object().ok_or("invalid_state")?;
    let new = new.as_object().ok_or("invalid_state")?;
    Ok(old
        .keys()
        .chain(new.keys())
        .filter(|p| old.get(*p) != new.get(*p))
        .map(String::as_str)
        .collect())
}

pub fn writer_scopes(cfg: &Value) -> Result<()> {
    for product in cfg["product"].as_array().ok_or("invalid_config")? {
        let product = product.as_str().ok_or("invalid_config")?;
        let mut prefix = product;
        while !prefix.is_empty() {
            if cfg["tests"]
                .as_array()
                .ok_or("invalid_config")?
                .iter()
                .any(|v| v == prefix)
            {
                return Err(format!("scope_conflict:product={product},tests={prefix}"));
            }
            prefix = prefix.rsplit_once('/').map_or("", |p| p.0);
        }
    }
    Ok(())
}
pub fn guard(s: &Value, now: &Value, action: &str) -> Result<()> {
    let before = &s["before"];
    if before["head"] != now["head"] || before["index"] != now["index"] {
        return Err("HEAD_or_index_changed".into());
    }
    let cfg = &s["config"];
    let under = |p: &str, key: &str| {
        cfg[key].as_array().is_some_and(|paths| {
            paths.iter().filter_map(Value::as_str).any(|root| {
                p == root
                    || p.strip_prefix(root)
                        .is_some_and(|rest| rest.starts_with('/'))
            })
        })
    };
    let writer = matches!(action, "red" | "tests" | "implement");
    if writer {
        writer_scopes(cfg)?;
    }
    let post_spike = action == "spec"
        && s["journal"]
            .as_array()
            .unwrap()
            .iter()
            .rev()
            .find(|row| row["type"] != "main_baseline")
            .is_some_and(|row| row["step"] == "gate_spike");
    let old = if post_spike {
        &s["initial_files"]
    } else {
        &before["files"]
    };
    let files = &now["files"];
    let mut forbidden = Vec::new();
    for path in changes(old, files)? {
        let allowed = match action {
            "implement" => under(path, "product") && !under(path, "tests"),
            "invalidate" => ["product", "tests", "contracts", "specs"]
                .iter()
                .any(|key| under(path, key)),
            "spike" => under(path, "product") || under(path, "tests"),
            "red" | "tests" => under(path, "tests"),
            "spec" => under(path, "specs"),
            "contract" => under(path, "contracts"),
            _ => false,
        };
        if !allowed
            || (writer && (under(path, "specs") || under(path, "contracts")))
            || [old, files]
                .iter()
                .any(|map| map[path].as_str().is_some_and(|v| v.starts_with("link:")))
        {
            forbidden.push(path);
        }
    }
    if !forbidden.is_empty() {
        return Err(format!("outside_scope:{}", forbidden.join(",")));
    }
    Ok(())
}

pub fn require_red(s: &Value, check_match: bool) -> Result<()> {
    let enforce = check_match && s["mode"] == "enforce";
    if s["spec_order"] == "tests-first" {
        let red = &s["red_evidence"];
        if red["snapshot"].as_str().is_none_or(str::is_empty)
            || ["flow_id", "diff_base", "spec_hash"]
                .iter()
                .any(|k| red[*k] != s[*k])
        {
            return Err("red_required".into());
        }
        let test = &s["last_checks"]["test"];
        if enforce
            && (test["exit"] != 0
                || test["reason"] != "passed"
                || ["test_id", "test_hash", "test_sha256", "test_path"]
                    .iter()
                    .any(|k| red[*k].as_str().is_none_or(str::is_empty) || red[*k] != test[*k]))
        {
            return Err("regression_mismatch".into());
        }
    }
    Ok(())
}
pub fn require_green(s: &Value) -> Result<()> {
    let enforce = s["mode"] == "enforce";
    if enforce
        && (s.get("local_checks").is_some()
            || s["config"]["local_checks"]
                .as_array()
                .is_some_and(|a| !a.is_empty()))
    {
        for item in gate::checks(s)? {
            let name = field(&item, "id")?;
            let proof = &s["last_checks"][name];
            if item["required"] == true && (proof["exit"] != 0 || proof["reason"] != "passed") {
                return Err(format!("required_local_check_not_passed:{name}"));
            }
        }
    }
    Ok(())
}
pub fn require(s: &Value, gate: &str, keys: &[&str]) -> Result<()> {
    if s["gates"][gate] != "approved"
        || keys
            .iter()
            .any(|k| s[*k].as_str().is_none_or(str::is_empty) || s["approvals"][gate][*k] != s[*k])
    {
        return Err("approval_required".into());
    }
    Ok(())
}

pub fn authorize(s: &Value, current: &Value) -> Result<()> {
    require_red(s, true)?;
    require_green(s)?;
    for (key, binding) in [
        ("snapshot", "snapshot"),
        ("spec_hash", "spec_hash"),
        ("base", "diff_base"),
    ] {
        if current[key] != s[binding] {
            return Err(format!("stale_{key}"));
        }
    }
    if s["route"] == "contract-first" {
        if current["contract_hash"] != s["contract_hash"] {
            return Err("stale_contract".into());
        }
        require(s, "gate_contract", &["contract_hash", "flow_id"])?;
    }
    if s["route"] == "prototype-first" {
        require(s, "gate_spike", &["flow_id"])?;
    }
    if s["route"] != "light" {
        require(s, "gate_a", &["spec_hash", "flow_id"])?;
    }
    require(
        s,
        "gate_b",
        &["snapshot", "spec_hash", "diff_base", "flow_id"],
    )
}

pub fn validate(s: &Value, now: &Value) -> Result<()> {
    let binding = workspace::evidence(s, now)?;
    if s["step"] == "publish" {
        return authorize(s, &binding);
    }
    guard(s, now, "read_only")?;
    if ["snapshot", "spec_hash", "contract_hash"]
        .iter()
        .any(|k| binding[*k] != s[*k])
    {
        return Err("stale_evidence".into());
    }
    Ok(())
}

pub fn preflight(s: &Value, root: &Path, compact: bool, note: &mut Option<Value>) -> Result<Value> {
    let status = if s["config"].get("task_budget").is_some() {
        let status = budget::report(s)?;
        if status["paused"] == true {
            *note = Some(guidance::pause(&status));
            return Err(
                "task_budget_paused: inspect next, refresh usage, extend-budget or abort".into(),
            );
        }
        Some(status)
    } else {
        None
    };
    validate(s, &workspace::inspect(s)?)?;
    view::project(s, root, compact, status)
}

pub fn git_check() -> Result<Value> {
    workspace::identity()?;
    // Coordinate with Python's exclusive flock. A copied fixture may not have a lock yet.
    let path = Path::new(".agents/deliver/engine.lock");
    let lock = match workspace::regular(path) {
        Ok(file) => {
            // SAFETY: the File owns this descriptor until the end of the function.
            if unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_SH) } != 0 {
                return Err("lock_failed".into());
            }
            Some(file)
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => None,
        Err(_) => return Err("unsafe_lock_file".into()),
    };
    let s = state::load(false)?;
    let now = workspace::inspect(&s)?;
    let git = checked(&s, &now)?;
    if lock.is_none() && path.try_exists().unwrap_or(true) {
        return Err("changed_during_action".into());
    }
    let mut result = view::select(&s, "flow_id revision step");
    result["git"] = git;
    Ok(result)
}
pub fn checked(s: &Value, now: &Value) -> Result<Value> {
    let step = field(s, "step")?;
    if matches!(
        step,
        "implement" | "tests" | "red" | "spike" | "spec" | "contract"
    ) {
        guard(s, now, step)?;
    } else {
        validate(s, now)?;
    }
    Ok(
        json!({"main_unchanged":true,"main_branch":s["main_before"]["branch"],"branch":now["branch"],"head":now["head"],"changed_since_event":changes(&s["before"]["files"],&now["files"])?}),
    )
}
