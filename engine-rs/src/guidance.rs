use crate::workspace;
use regex::Regex;
use serde_json::{json, Value};
use std::{path::Path, sync::LazyLock};

static TABLE: LazyLock<Value> =
    LazyLock::new(|| serde_json::from_str(include_str!("guidance.json")).unwrap());
static SECRET: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(&format!("(?i){}", TABLE["secret"].as_str().unwrap())).unwrap());

pub fn clean(value: &mut Value) {
    match value {
        Value::String(s) if SECRET.is_match(s) => *s = "[redacted]".into(),
        Value::Array(a) => a.iter_mut().for_each(clean),
        Value::Object(o) => o.values_mut().for_each(clean),
        _ => (),
    }
}
pub fn pause(status: &Value) -> Value {
    let missing: Vec<_> = ["cost_usd", "tokens"]
        .into_iter()
        .filter(|k| {
            status["limits"].get(k).is_some()
                && status["unavailable"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .any(|v| v == k)
        })
        .collect();
    let issue = status["usage_issue"].as_str().unwrap_or("missing_cost");
    let key = if missing.is_empty() {
        "reached"
    } else if issue == "resume_required" {
        issue
    } else {
        "missing_cost"
    };
    let mut note = TABLE["pauses"][key].clone();
    if !missing.is_empty() {
        note["reason"] = json!(issue);
    }
    note["reached"] = status["reached"].clone();
    note["unavailable"] = json!(missing);
    note
}

pub fn metadata(path: &Path) -> Option<Value> {
    if path.symlink_metadata().ok()?.len() > 65536 {
        return None;
    }
    serde_json::from_slice(&workspace::read_regular(path).ok()?).ok()
}

pub fn latest(s: &Value) -> Option<(u64, std::path::PathBuf)> {
    let folder = workspace::safe(&format!(
        ".agents/deliver/checks/{}/{}",
        s["flow_id"].as_str()?,
        s["revision"]
    ))?;
    let mut newest = 0;
    for entry in folder.read_dir().ok()? {
        let name = entry.ok()?.file_name();
        let name = name.to_str()?;
        if name.bytes().all(|c| c.is_ascii_digit()) {
            newest = newest.max(name.parse::<u64>().ok()?);
        }
    }
    let path = folder.join(newest.to_string());
    (newest > 0 && path.symlink_metadata().ok()?.is_dir()).then_some((newest, path))
}

pub fn detail(doc: &Value) -> Option<&str> {
    if doc["reason"] != "expected_failure_missing" {
        return None;
    }
    // Attempt files are local input. Never echo arbitrary report content.
    match doc["detail"].as_str()? {
        code @ ("wrong_exit"
        | "report_missing"
        | "invalid_report"
        | "import_error"
        | "test_error"
        | "not_assertion"
        | "marker_missing"
        | "target_missing"
        | "duplicate_target"
        | "target_path_mismatch"
        | "target_not_failed"
        | "unexpected_skip"
        | "wrong_failure_target"
        | "multiple_failures"
        | "inventory_mismatch"
        | "test_file_missing") => Some(code),
        _ => None,
    }
}

pub fn attempt(s: &Value) -> Option<Value> {
    let (n, path) = latest(s)?;
    let doc = metadata(&path.join("rejected.json"))?;
    if doc["step"] != s["step"] {
        return None;
    }
    let reason = doc["reason"].as_str()?;
    let mut note = TABLE["attempts"].get(reason)?.clone();
    if note["next_action"] == "STEP" {
        note["next_action"] = s["step"].clone();
    }
    if reason == "expected_failure_missing" {
        for name in ["test.json", "recheck.json"] {
            if let Some(check) = metadata(&path.join(name)).filter(|v| v["reason"] == reason) {
                let Some(code) = check["exit"].as_i64() else {
                    continue;
                };
                if let Some(detail) = detail(&check) {
                    note["detail"] = json!(detail);
                }
                note["exit"] = json!(code);
                note["hint"] = TABLE["red"][match code {
                    0 => 0,
                    1 => 1,
                    _ => 2,
                }]
                .clone();
                break;
            }
        }
    }
    note["revision"] = s["revision"].clone();
    note["attempt"] = json!(n);
    Some(note)
}

pub fn current(s: &Value, problems: &[String]) -> Option<Value> {
    for code in [
        "main_confirmation_required",
        "workspace_unavailable",
        "new_intake_required",
        "HEAD_or_index_changed",
        "outside_scope",
    ] {
        if problems.iter().any(|x| x == code) {
            return Some(if code == "workspace_unavailable" {
                TABLE["workspace"].clone()
            } else {
                TABLE["attempts"][code].clone()
            });
        }
    }
    match s["step"].as_str()? {
        "gate_b" if !problems.is_empty() => {
            if s["publication"].as_object().is_some_and(|p| !p.is_empty()) {
                return Some(TABLE["pending"].clone());
            }
            let mut note = TABLE["incomplete"].clone();
            if let Some(reason) = problems.iter().find(|code| {
                TABLE["drift"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .any(|s| s == *code)
            }) {
                note["reason"] = json!(reason);
            }
            Some(note)
        }
        "ci" => {
            let last = s["journal"].as_array()?.last()?;
            (matches!(last["type"].as_str(), Some("ci" | "sync_ci"))
                && last["evidence"]["missing_checks"]
                    .as_array()
                    .is_some_and(|a| !a.is_empty()))
            .then(|| TABLE["missing_ci"].clone())
        }
        "red" | "green" => attempt(s),
        _ => None,
    }
}

pub fn error(reason: &str, compact: bool, note: Option<Value>) -> Value {
    let code = reason.split(':').next().unwrap_or_default();
    let message = if SECRET.is_match(reason) {
        if code.bytes().all(|b| b.is_ascii_alphabetic() || b == b'_') {
            format!("{code}:[redacted]")
        } else {
            "[redacted]".to_string()
        }
    } else {
        reason.to_owned()
    };
    let mut result = json!({"accepted":false,"reason":message});
    if matches!(
        code,
        "command_start_failed"
            | "command_timeout"
            | "target_not_passed"
            | "expected_failure_missing"
    ) {
        if let Some((_, path)) = reason.split_once(':') {
            if path.starts_with(".agents/deliver/checks/") && path.ends_with(".log") {
                result["log"] = json!(path)
            }
        }
    }
    if compact && message.chars().count() > 480 {
        result["truncated"] = json!(true);
        result["reason"] = json!(message.chars().take(480).collect::<String>());
    }
    let note = note.or_else(|| (code == "regression_report_required").then(|| json!({
        "reason": code,
        "next_action": "configure_regression_report",
        "hint": "For tests-first, set regression.format (junit, pytest or jest), regression.path and regression.id. Configure the project test command to write a fresh DELIVER_TEST_REPORT. Keep active flows on their original engine."
    })));
    if let Some(n) = note.or_else(|| TABLE["rejected"].get(code).cloned()) {
        result["diagnostic"] = n;
    }
    result
}

#[test]
fn test_sensitive_arguments() {
    for flag in [
        "--password",
        "--api-key",
        "--access-token",
        "--client-secret",
        "--passwd",
        "--authorization",
        "--token",
        "--private-key",
        "--cookie",
    ] {
        for separator in [" ", "=", "\t"] {
            let text = format!("example {flag}{separator}private-demo");
            let mut proof = json!({"review":[{"summary":text}],"deviations":[text],
                       "publication_plan":{"message":text},"matrix":{"gap":text}});
            clean(&mut proof);
            assert!(
                !proof.to_string().contains("private-demo"),
                "{flag}{separator:?}"
            );
        }
    }
    let mut benign = json!("test token handling");
    clean(&mut benign);
    assert_eq!(benign, "test token handling");
}
