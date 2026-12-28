use crate::{canonical::digest, workspace, Result};
use serde_json::Value;
use std::{collections::HashSet, path::Path};

pub fn sha(v: &Value, git: bool) -> bool {
    v.as_str().is_some_and(|s| {
        (s.len() == 64 || git && s.len() == 40)
            && s.bytes()
                .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
    })
}

pub fn field<'a>(s: &'a Value, k: &str) -> Result<&'a str> {
    s[k].as_str().ok_or_else(|| "invalid_state".to_owned())
}

pub fn validate(s: &Value) -> Result<()> {
    if !matches!(s["mode"].as_str(), Some("enforce" | "shadow")) {
        return Err("unsupported_state".into());
    }
    if (!s["forge"].is_null() && !matches!(s["forge"].as_str(), Some("github" | "gitlab")))
        || !sha(&s["diff_base"], true)
        || ["snapshot", "spec_hash", "contract_hash"]
            .iter()
            .any(|k| !sha(&s[*k], false))
    {
        return Err("invalid_binding".into());
    }
    if s.get("pushed_sha").is_some_and(|v| !sha(v, true))
        || s.get("mr_id").is_some_and(|v| {
            !v.as_str()
                .is_some_and(|t| !t.is_empty() && t.bytes().all(|c| c.is_ascii_digit()))
        })
    {
        return Err("invalid_publication".into());
    }
    if let Some(expected) = s["repository_profile"].get("commands_digest") {
        if *expected != digest(&s["local_checks"]) {
            return Err("unconfirmed_local_checks".into());
        }
    }
    let route = field(s, "route")?;
    let class = field(s, "class")?;
    let allowed = match route {
        "light" => class == "patch",
        "spec" | "prototype-first" => matches!(class, "minor" | "major"),
        "contract-first" => class == "major",
        _ => return Err("invalid_route".into()),
    };
    let order = field(s, "spec_order")?;
    if !matches!(order, "code-first" | "tests-first") {
        return Err("invalid_order".into());
    }
    let step = field(s, "step")?;
    let compatible = match step {
        "classify" | "spec" | "spec_review" | "gate_a" => route != "light",
        "contract" | "gate_contract" => route == "contract-first",
        "spike" | "gate_spike" => route == "prototype-first",
        "red" => order == "tests-first",
        "intake" | "worktree" | "implement" | "tests" | "green" | "review" | "gate_b"
        | "publish" | "ci" | "blocked" | "done" | "aborted" => true,
        _ => false,
    };
    if !allowed || !compatible {
        return Err("incompatible_route".into());
    }
    let rows = s["journal"].as_array().ok_or("invalid_journal")?;
    let mut ids = HashSet::new();
    if rows.is_empty()
        || s["revision"].as_u64() != Some((rows.len() - 1) as u64)
        || rows[rows.len() - 1]["next_step"] != step
    {
        return Err("invalid_journal".into());
    }
    for (i, row) in rows.iter().enumerate() {
        if !ids.insert(row["event_id"].as_str().ok_or("invalid_journal")?)
            || row["revision"].as_u64() != Some(i as u64)
            || (i > 0 && rows[i - 1]["next_step"] != row["step"])
        {
            return Err("invalid_journal".into());
        }
    }
    if matches!(step, "ci" | "done") && (s["mr_id"].is_null() || s["pushed_sha"].is_null()) {
        return Err("missing_publication".into());
    }
    if step == "publish" && s["gates"]["gate_b"] != "approved" {
        return Err("gate_b_required".into());
    }
    Ok(())
}

const STATE: &str = ".agents/deliver/state.json";

/// Deliver 3 has one execution mode. Never consult or alter 2.x preferences.
pub fn engine_mode() -> Result<Value> {
    let path = Path::new(STATE);
    if path.try_exists().map_err(|_| "unsafe_state_file")? || path.is_symlink() {
        load(false)?;
    }
    Ok(serde_json::json!({"mode":"enforce"}))
}

pub fn load(shadow: bool) -> Result<Value> {
    Ok(read_state(shadow, false)?.0)
}

pub fn migration_source() -> Result<(Value, Vec<u8>)> {
    read_state(false, true)
}

fn read_state(shadow: bool, allow_legacy: bool) -> Result<(Value, Vec<u8>)> {
    let location = workspace::identity()?;
    let path = if shadow {
        Path::new(".agents/deliver/shadow.json")
    } else {
        crate::ready::state_path()
    };
    if path.is_symlink() {
        return Err("unsafe_state_file".into());
    }
    let bytes = workspace::read_regular(path).map_err(|e| {
        if e.kind() == std::io::ErrorKind::NotFound {
            format!("[Errno 2] No such file or directory: '{}'", path.display())
        } else {
            "unsafe_state_file".into()
        }
    })?;
    let mut s = crate::profile::strict(std::str::from_utf8(&bytes).map_err(|_| "invalid_json")?)
        .ok_or("invalid_json")?;
    if allow_legacy && s["version"] == 1 {
        return Ok((s, bytes));
    }
    if s["version"] != 2 {
        return Err("unsupported_state_use_migrate_for_v1".into());
    }
    verify(&mut s)?;
    // Queue resume is read-only. A different client session cannot silently
    // take over a claim whose main-checkout guard is bound to the original ID.
    if s.get("claim").is_some() {
        let session = crate::budget::session(&s);
        if session.trim().is_empty() {
            return Err("claim_session_required".into());
        }
        if s["session_id"] != session {
            return Err("claim_session_changed".into());
        }
    }
    if (s["mode"] == "shadow") != shadow {
        return Err("wrong_mode".into());
    }
    for k in ["worktree", "main", "branch"] {
        if s[k] != location[k] {
            return Err("wrong_worktree_or_branch".into());
        }
    }
    Ok((s, bytes))
}

pub fn verify(s: &mut Value) -> Result<()> {
    let checksum = s.as_object_mut().ok_or("invalid_state")?.remove("checksum");
    if checksum.as_ref().and_then(Value::as_str) != Some(&digest(s)) {
        return Err("state_checksum_mismatch".into());
    }
    if s["version"] != 2 {
        return Err("unsupported_state".into());
    }
    validate(s)?;
    Ok(())
}
