//! Retain active check evidence. Watchdog writes only notification claims.
use crate::{
    alerts::{emit, enabled},
    batch, budget,
    reconcile::Mode,
    reports, state, storage, Result,
};
use chrono::{DateTime, Utc};
use serde_json::{json, Value};
use std::{
    collections::BTreeSet,
    ffi::CString,
    io::{self, Write},
    os::fd::AsRawFd,
    path::{Path, PathBuf},
    time::{Duration, SystemTime},
};

fn age(at: &Value) -> Result<i64> {
    let now: DateTime<Utc> = SystemTime::now().into();
    Ok((now - budget::timestamp(at)?).num_seconds())
}

fn numbered(root: &Path) -> Result<Vec<PathBuf>> {
    static DECIMAL: std::sync::LazyLock<regex::Regex> =
        std::sync::LazyLock::new(|| regex::Regex::new(r"^\d+$").unwrap());
    let mut dirs = vec![];
    for entry in root.read_dir().map_err(|_| "read_failed")? {
        let entry = entry.map_err(|_| "read_failed")?;
        if entry
            .file_name()
            .to_str()
            .is_some_and(|name| DECIMAL.is_match(name))
            && entry.file_type().is_ok_and(|t| t.is_dir())
        {
            dirs.push(entry.path());
        }
    }
    Ok(dirs)
}

pub fn prune(shadow: bool) -> Result<Value> {
    if shadow {
        return Err("enforce_only".into());
    }
    let _lock = storage::lock()?;
    let s = state::load(false)?;
    if !matches!(s["step"].as_str(), Some("done" | "aborted")) {
        return Ok(json!({"removed":0,"reason":"active_flow"}));
    }
    let end = &s["journal"]
        .as_array()
        .and_then(|a| a.last())
        .ok_or("invalid_journal")?["at"];
    // Deletion requires an unambiguous end time, including the UTC offset.
    let end = DateTime::parse_from_rfc3339(end.as_str().ok_or("invalid_journal")?)
        .map_err(|_| "invalid_journal")?;
    let now: DateTime<Utc> = SystemTime::now().into();
    if now.signed_duration_since(end).num_days() < 30 {
        return Ok(json!({"removed":0,"reason":"retention_window"}));
    }
    let root = reports::log_root(&s)?;
    if !root.is_dir() {
        return Ok(json!({"removed":0}));
    }
    let mut keys = BTreeSet::from(["build", "test", "coverage", "recheck"]);
    if let Some(rows) = s.get("local_checks") {
        for row in rows.as_array().ok_or("invalid_local_checks")? {
            keys.insert(state::field(row, "id")?);
        }
    }
    let mut removed = 0;
    for revision in numbered(&root)? {
        for folder in numbered(&revision)? {
            let dir = crate::workspace::pinned(&folder).map_err(|_| "unsafe_log_directory")?;
            for entry in folder.read_dir().map_err(|_| "read_failed")? {
                let entry = entry.map_err(|_| "read_failed")?;
                let file = entry.file_name();
                let Some(name) = file.to_str() else { continue };
                let owned = name == "rejected.json"
                    || name.rsplit_once('.').is_some_and(|(key, ext)| {
                        keys.contains(key) && matches!(ext, "log" | "json" | "report")
                    });
                if !owned || !entry.file_type().is_ok_and(|t| t.is_file()) {
                    continue;
                }
                let name = CString::new(name).map_err(|_| "unsafe_path")?;
                // SAFETY: a single entry name from read_dir, no slash. unlinkat does
                // not follow a final symlink and cannot remove a directory with flags 0.
                if unsafe { libc::unlinkat(dir.as_raw_fd(), name.as_ptr(), 0) } != 0 {
                    return Err("log_removal_failed".into());
                }
                removed += 1;
            }
        }
    }
    Ok(json!({"removed":removed}))
}

fn scan(minutes: i64, local: bool) -> Result<Value> {
    let summary = reports::status_all()?;
    let mut stalled = vec![];
    for row in summary["flows"].as_array().unwrap() {
        if row["version"] != 2
            || !enabled(row)
            || matches!(
                row["step"].as_str(),
                Some("blocked" | "gate_a" | "gate_b" | "gate_contract" | "gate_spike")
            )
        {
            continue;
        }
        let elapsed = age(&row["updated"])? / 60;
        if elapsed >= minutes {
            stalled.push(
                json!({"branch":row["branch"],"minutes":elapsed,"emitted":emit(row,"stalled")}),
            );
        }
    }
    let mut result = json!({"stalled":stalled,"errors":summary["errors"]});
    if !local {
        result["github"] = batch::scan(Mode::Probe)?;
    }
    Ok(result)
}

pub fn watchdog(args: &[&str], shadow: bool) -> Result<Value> {
    if shadow {
        return Err("shadow_watchdog_forbidden".into());
    }
    let (mut minutes, mut interval, mut local) = (60i64, None, false);
    let mut it = args.iter().copied();
    while let Some(arg) = it.next() {
        if arg == "--local-only" {
            local = true;
            continue;
        }
        let (key, raw) = match arg.split_once('=') {
            Some(v) => v,
            None => (arg, it.next().ok_or("invalid_argument")?),
        };
        let value = raw.parse::<i64>().map_err(|_| "invalid_argument")?;
        match key {
            "--interval" => interval = Some(value),
            "--minutes" => minutes = value,
            _ => return Err("invalid_argument".into()),
        }
    }
    if interval.is_some_and(|v| v < 10) {
        return Err("watchdog_interval_minimum_10_seconds".into());
    }
    if minutes < 1 {
        return Err("invalid_stall_threshold".into());
    }
    let Some(delay) = interval else {
        return scan(minutes, local);
    };
    loop {
        let result = scan(minutes, local)?;
        {
            let mut out = io::stdout().lock();
            writeln!(out, "{result}")
                .and_then(|_| out.flush())
                .map_err(|_| "output_failed")?;
        }
        std::thread::sleep(Duration::from_secs(delay as u64));
    }
}
