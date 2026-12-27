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

fn preference() -> Result<std::path::PathBuf> {
    Ok(std::env::home_dir()
        .ok_or("missing_home")?
        .join(".config/deliver/engine-mode.json"))
}

pub fn set_default(mode: &str, shadow: bool) -> Result<Value> {
    use std::{fs, os::unix::fs::DirBuilderExt};
    const INVALID: &str = "invalid_preference_target";
    if shadow {
        return Err(INVALID.into());
    }
    let path = preference()?;
    let parent = path.parent().ok_or(INVALID)?;
    fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(parent)
        .map_err(|_| INVALID)?;
    let current = || -> Result<_> {
        if parent.is_symlink() {
            return Err(INVALID.into());
        }
        match workspace::read_regular(&path) {
            Ok(bytes) => Ok(Some(bytes)),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
            Err(_) => Err(INVALID.into()),
        }
    };
    let before = current()?;
    let value = serde_json::json!({"mode":mode});
    crate::storage::atomic_checked(&path, &value, || {
        if current()? != before {
            return Err(INVALID.into());
        }
        Ok(())
    })?;
    Ok(value)
}

pub fn engine_mode() -> Result<Value> {
    let path = Path::new(STATE);
    let mode = if path.try_exists().map_err(|_| "unsafe_state_file")? || path.is_symlink() {
        let state = load_inner(false, true)?;
        if state["version"] == 1 {
            "legacy".to_owned()
        } else {
            field(&state, "mode")?.to_owned()
        }
    } else if let Some(value) = std::env::var_os("DELIVER_ENGINE").filter(|v| !v.is_empty()) {
        value.into_string().map_err(|_| "invalid_engine_mode")?
    } else {
        let path = preference()?;
        match workspace::read_regular(&path) {
            Ok(data) => {
                let pref: Value = serde_json::from_slice(&data).map_err(|_| "invalid_json")?;
                pref["mode"]
                    .as_str()
                    .ok_or("invalid_engine_mode")?
                    .to_owned()
            }
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => "legacy".to_owned(),
            Err(_) => return Err("invalid_preference_target".into()),
        }
    };
    if !matches!(mode.as_str(), "legacy" | "enforce") {
        return Err("invalid_engine_mode".into());
    }
    Ok(serde_json::json!({"mode":mode}))
}

pub fn load(shadow: bool) -> Result<Value> {
    load_inner(shadow, false)
}

fn load_inner(shadow: bool, allow_legacy: bool) -> Result<Value> {
    Ok(read_state(shadow, allow_legacy)?.0)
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
    let mut s: Value = serde_json::from_slice(&bytes).map_err(|_| "invalid_json")?;
    if allow_legacy && s["version"] == 1 {
        return Ok((s, bytes));
    }
    if s["version"] != 2 {
        return Err("unsupported_state_use_migrate_for_v1".into());
    }
    verify(&mut s)?;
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
