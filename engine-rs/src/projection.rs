//! Rebuild derived documents from the committed journal, including on replay.
use crate::{
    budget::iso,
    gate::{git, hash},
    metrics::timestamp,
    routes,
    state::field,
    storage::atomic,
    Result,
};
use chrono::{SecondsFormat, Utc};
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    fs,
    os::unix::fs::DirBuilderExt,
    path::{Path, PathBuf},
    time::SystemTime,
};

pub fn now() -> String {
    let now = chrono::DateTime::<Utc>::from(SystemTime::now());
    now.to_rfc3339_opts(
        if now.timestamp_subsec_micros() == 0 {
            SecondsFormat::Secs
        } else {
            SecondsFormat::Micros
        },
        true,
    )
}

pub fn stage(step: &str) -> &str {
    match step {
        "intake" | "worktree" | "classify" | "spike" | "gate_spike" | "contract"
        | "gate_contract" | "spec" | "spec_review" | "gate_a" | "tests" | "red" | "implement"
        | "green" | "review" | "gate_b" | "publish" | "ci" | "blocked" | "done" | "aborted" => step,
        _ => "unknown",
    }
}

fn completion(v: &Value) -> Result<chrono::DateTime<Utc>> {
    static FORMAT: std::sync::LazyLock<regex::Regex> = std::sync::LazyLock::new(|| {
        regex::Regex::new(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-5][0-9](?:\.[0-9]+)?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])?$").unwrap()
    });
    if !v.as_str().is_some_and(|s| FORMAT.is_match(s)) {
        return Err("invalid completion".into());
    }
    timestamp(v)
}

pub fn metrics(s: &Value) -> Result<Value> {
    let mut ids = std::collections::BTreeSet::new();
    let mut rows = vec![];
    for row in s["journal"].as_array().ok_or("invalid_journal")? {
        if ids.insert(field(row, "event_id")?) {
            rows.push(row);
        }
    }
    let first = rows.first().ok_or("invalid_journal")?;
    let last = rows.last().unwrap();
    let start = timestamp(&first["at"])?;
    let mut cutoff = timestamp(&last["at"])?;
    let proof = &last["evidence"];
    if s["step"] == "done"
        && matches!(last["type"].as_str(), Some("ci" | "sync_ci"))
        && proof["status"] == "success"
        && s["pushed_sha"]
            .as_str()
            .is_some_and(|sha| !sha.trim().is_empty())
        && proof["sha"] == s["pushed_sha"]
    {
        if let (Ok(end), Some(published)) = (
            completion(&proof["completed_at"]),
            rows.iter()
                .rev()
                .find(|r| r["type"] == "published" && r["next_step"] == "ci"),
        ) {
            if timestamp(&published["at"])? <= end && end <= cutoff {
                cutoff = end
            }
        }
    }
    let mut stages = BTreeMap::<&str, f64>::new();
    let mut failures = BTreeMap::<String, u64>::new();
    let mut interventions = 0;
    let mut seconds = 0.0;
    for (i, row) in rows.iter().enumerate() {
        let e = &row["evidence"];
        if (row["type"] == "published" && row["source"] == "operator") || e["intervention"] == true
        {
            interventions += 1
        }
        if matches!(row["type"].as_str(), Some("ci" | "sync_ci")) && e["status"] == "failed" {
            let k = e["failure_kind"]
                .as_str()
                .filter(|value| matches!(*value, "infrastructure" | "code" | "flaky"))
                .unwrap_or("unknown");
            *failures.entry(format!("ci_{k}")).or_default() += 1;
        } else if let Some(
            reason @ ("objections" | "check_failed" | "green_loop_limit" | "spec_review_limit"
            | "code_review_limit" | "pipeline_failed"),
        ) = row["reason"].as_str()
        {
            *failures.entry(reason.into()).or_default() += 1;
        }
        if let Some(next) = rows.get(i + 1) {
            let delta = timestamp(&next["at"])?.min(cutoff) - timestamp(&row["at"])?;
            let elapsed = delta.num_microseconds().ok_or("invalid_journal")?.max(0) as f64 / 1e6;
            let step = field(row, "next_step")?;
            let key = stage(step);
            *stages.entry(key).or_default() += elapsed;
            if !step.starts_with("gate_") && !matches!(step, "blocked" | "done" | "aborted") {
                seconds += elapsed
            }
        }
    }
    let session = s["session_id"].as_str().unwrap_or("");
    let host = s["host"]
        .as_str()
        .filter(|value| {
            matches!(
                *value,
                "codex" | "claude" | "antigravity" | "kimi-code" | "local" | "test"
            )
        })
        .unwrap_or("unknown");
    let session_hash = (host == "codex" && !session.is_empty() && s["session_changed"] != true)
        .then(|| hash(session));
    let status = match field(s, "step")? {
        k @ ("blocked" | "aborted" | "done") => k,
        _ => "open",
    };
    let data = match s["data_class"].as_str() {
        Some(k @ ("eval" | "fixture" | "live")) => k,
        None if matches!(host, "local" | "test") => "fixture",
        _ => "unknown",
    };
    let version = s["plugin_version"]
        .as_str()
        .filter(|v| {
            v.split('.').count() == 3
                && v.split('.')
                    .all(|p| !p.is_empty() && p.bytes().all(|b| b.is_ascii_digit()))
        })
        .unwrap_or("unknown");
    let route = match field(s, "route")? {
        r @ ("light" | "spec" | "prototype-first" | "contract-first") => r,
        _ => "unknown",
    };
    let mode = match field(s, "mode")? {
        m @ ("enforce" | "shadow") => m,
        _ => "unknown",
    };
    let mut row = json!({"version":2,"plugin_version":version,"stage_seconds":stages,"failures":failures,
 "recorded_interventions":interventions,"session_hash":session_hash,"route":route,"host":host,"mode":mode,
 "data_class":data,"status":status,"started":iso(start),"updated":iso(cutoff),"revision":s["revision"],"seconds":seconds});
    for k in ["ci_status", "pr_status", "delivery_status"] {
        row[k] = s.get(k).cloned().unwrap_or(json!("unknown"))
    }
    Ok(row)
}

pub fn project(s: &Value) -> Result<()> {
    if s["mode"] == "enforce" {
        let route = field(s, "route")?;
        let order = field(s, "spec_order")?;
        let steps = routes::steps(route, order)?;
        let mut step = field(s, "step")?;
        if step == "tests" && !steps.contains(&step) {
            step = "red"
        }
        let current = steps
            .iter()
            .position(|k| *k == step)
            .map_or(steps.len(), |i| i + 1);
        let progress = json!({"flow":format!("deliver {}",field(s,"branch")?),"session_id":s["session_id"],
 "steps":routes::labels(route,order)?,"current":current,"note":s.get("reason").unwrap_or(&s["step"]),
 "done":matches!(step,"done"|"aborted"),"ci_status":s["ci_status"],"pr_status":s["pr_status"],"delivery_status":s["delivery_status"]});
        atomic(Path::new(".agents/deliver/progress.json"), &progress)?;
    }
    let dir = PathBuf::from(git(&["rev-parse", "--git-common-dir"])?).join("deliver-metrics");
    if dir.is_symlink() {
        return Err("unsafe_metrics_directory".into());
    }
    fs::DirBuilder::new()
        .mode(0o700)
        .recursive(true)
        .create(&dir)
        .map_err(|e| e.to_string())?;
    atomic(
        &dir.join(format!("{}.json", hash(field(s, "flow_id")?))),
        &metrics(s)?,
    )
}

#[test]
#[ignore = "standalone projection replay in metrics_contract.py"]
fn replay() {
    let state: Value = serde_json::from_reader(std::io::stdin()).unwrap();
    println!("METRICS {}", json!(metrics(&state)));
}
