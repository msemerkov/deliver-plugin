//! Read-only projections of stored flows, GREEN evidence and check attempts.
use crate::{analysis, budget, gate, guidance, state, view, workspace, Result};
use regex::Regex;
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    path::{Path, PathBuf},
    sync::LazyLock,
};

pub fn status(mut s: Value, compact: bool) -> Result<Value> {
    if s["config"].get("task_budget").is_some() {
        s["task_budget"] = budget::report(&s)?;
    }
    let gate = matches!(
        s["step"].as_str(),
        Some("gate_a" | "gate_b" | "gate_spike" | "gate_contract")
    );
    Ok(if compact {
        view::compact_view(&s, gate)
    } else {
        s
    })
}

fn summary(root: &Path) -> Result<Option<Value>> {
    let path = root.join(".agents/deliver/state.json");
    if path.ancestors().any(Path::is_symlink) {
        return Err("unsafe_state_path".into());
    }
    if !path.is_file() {
        return Ok(None);
    }
    let bytes = workspace::read_regular(&path).map_err(|_| "read_failed")?;
    let mut s: Value = serde_json::from_slice(&bytes).map_err(|_| "invalid_json")?;
    if s["version"] == 1 {
        return Ok(Some(
            json!({"version":1,"worktree":root,"step":s["current_step_name"]}),
        ));
    }
    state::verify(&mut s)?;
    if s["mode"] != "enforce"
        || s["worktree"] != json!(root)
        || s["branch"] != workspace::git(root, &["branch", "--show-current"])?
    {
        return Err("wrong_worktree_or_branch".into());
    }
    if matches!(s["step"].as_str(), Some("done" | "aborted")) {
        return Ok(None);
    }
    let mut out=view::select(&s,"version flow_id worktree branch revision step reason route ci_status pr_status delivery_status mr_id host data_class");
    out["updated"] = s["journal"]
        .as_array()
        .and_then(|a| a.last())
        .and_then(|e| e.get("at"))
        .ok_or("invalid_journal")?
        .clone();
    out["notifications"] = s["config"]
        .get("notifications")
        .cloned()
        .unwrap_or(json!(true));
    Ok(Some(out))
}

pub fn status_all() -> Result<Value> {
    let (mut flows, mut errors) = (Vec::new(), Vec::new());
    for root in gate::git(&["worktree", "list", "--porcelain", "-z"])?
        .split('\0')
        .filter_map(|line| line.strip_prefix("worktree "))
    {
        match summary(Path::new(root)) {
            Ok(Some(v)) => flows.push(v),
            Ok(None) => (),
            Err(_) => errors.push(json!({"worktree":root,"reason":"invalid_or_unreadable_state"})),
        }
    }
    Ok(json!({"flows":flows,"errors":errors}))
}

fn requirements(s: &Value) -> Result<Vec<String>> {
    static EXPLICIT: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^\s*(?:[-*]\s+)?([BU]\d+)\b").unwrap());
    static LIGHT: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^(?:[-*]|\d+[.)])\s+\S").unwrap());
    let mut ids = Vec::new();
    let mut number = 0;
    for v in s["config"]["specs"].as_array().ok_or("invalid_paths")? {
        let name = v.as_str().ok_or("unsafe_path")?;
        let path = workspace::safe_relative(name)?;
        if !path.is_file() {
            continue;
        }
        let text = String::from_utf8(workspace::read_regular(&path).map_err(|_| "read_failed")?)
            .map_err(|_| "invalid_text")?;
        for line in text.lines() {
            if let Some(m) = EXPLICIT.captures(line) {
                ids.push(m[1].to_owned());
            } else if s["route"] == "light" && LIGHT.is_match(line) {
                number += 1;
                ids.push(format!("P{number}"));
            }
        }
    }
    if ids.is_empty() && s["route"] == "light" {
        ids.push("P1".into());
    }
    Ok(ids)
}

pub fn matrix(s: &Value, template: bool) -> Result<Value> {
    if template {
        let mut seen = BTreeSet::new();
        let mut rows = Vec::new();
        for id in requirements(s)? {
            if !seen.insert(id.clone()) {
                return Err(format!("duplicate_requirement:{id}"));
            }
            rows.push(json!({"id":id,"tests":[]}));
        }
        let hashes = workspace::evidence(s, &json!({"files":{}}))?;
        let fmt = s["config"]["regression"]["format"]
            .as_str()
            .filter(|v| !v.is_empty())
            .unwrap_or(if s["spec_order"] == "tests-first" {
                "script"
            } else {
                "none"
            });
        return Ok(
            json!({"flow_id":s["flow_id"],"spec_hash":hashes["spec_hash"],"contract_hash":hashes["contract_hash"],"format":fmt,"requirements":rows}),
        );
    }
    let journal = s["journal"].as_array().ok_or("invalid_journal")?;
    let Some(mut out) = view::matrix(s, journal)? else {
        return Ok(
            json!({"status":"missing","covered":[],"uncovered":requirements(s)?,"requirements":[]}),
        );
    };
    if out["status"] == "current" {
        let index = out["green_revision"].as_u64().ok_or("invalid_matrix")? as usize;
        let data = journal[index]["evidence"]["matrix"]
            .as_object()
            .ok_or("invalid_matrix")?;
        let obj = out.as_object_mut().unwrap();
        obj.extend(data.clone());
        for key in ["flow_id", "snapshot", "spec_hash", "contract_hash"] {
            obj.insert(key.into(), s[key].clone());
        }
    }
    Ok(out)
}

fn numbered(parent: &Path) -> Result<Vec<(u64, PathBuf)>> {
    let mut entries = Vec::new();
    for entry in parent.read_dir().map_err(|_| "read_failed")? {
        let e = entry.map_err(|_| "read_failed")?;
        let name = e.file_name();
        let Some(name) = name.to_str() else { continue };
        if name.len() <= 16
            && name.bytes().all(|c| c.is_ascii_digit())
            && e.file_type().is_ok_and(|t| t.is_dir())
        {
            entries.push((name.parse().map_err(|_| "invalid_attempt")?, e.path()));
        }
    }
    entries.sort_by_key(|e| e.0);
    Ok(entries)
}

pub fn log_root(s: &Value) -> Result<PathBuf> {
    let flow = state::field(s, "flow_id")?;
    if flow.is_empty()
        || !flow
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
    {
        return Err("invalid_flow_id".into());
    }
    workspace::safe_relative(&format!(".agents/deliver/checks/{flow}"))
}

fn history(s: &Value, rows: &[Value]) -> Result<Vec<Value>> {
    let root = log_root(s)?;
    let mut result = Vec::new();
    if !root.is_dir() {
        return Ok(result);
    }
    let mut names = BTreeSet::from(["recheck".to_owned()]);
    for check in gate::checks(s)? {
        let key = state::field(&check, "id")?;
        if key.is_empty()
            || !key
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
        {
            return Err("invalid_local_check_id".into());
        }
        names.insert(key.to_owned());
    }
    let mut accepted = BTreeMap::new();
    for row in rows {
        if let Some(checks) = row["evidence"]["checks"].as_object() {
            for check in checks.values() {
                if let Some(log) = check["log"].as_str() {
                    accepted.insert(Path::new(log), check);
                }
            }
        }
    }
    for (revision, dir) in numbered(&root)? {
        for (attempt, folder) in numbered(&dir)? {
            let mut linked = false;
            let mut records = json!({});
            for key in &names {
                let doc = if let Some(record) =
                    accepted.get(folder.join(format!("{key}.log")).as_path())
                {
                    linked = true;
                    (*record).clone()
                } else {
                    guidance::metadata(&folder.join(format!("{key}.json"))).unwrap_or_default()
                };
                if doc.as_object().is_none_or(|o| o.is_empty()) {
                    continue;
                }
                let reason = doc["reason"]
                    .as_str()
                    .filter(|value| {
                        matches!(
                            *value,
                            "command_start_failed"
                                | "command_timeout"
                                | "command_failed"
                                | "expected_failure"
                                | "expected_failure_missing"
                                | "target_not_passed"
                                | "passed"
                                | "skipped"
                        )
                    })
                    .unwrap_or("unknown");
                records[key] = json!({"exit":doc["exit"].as_i64(),"reason":reason});
            }
            result.push(json!({"revision":revision,"attempt":attempt,"accepted":linked,"rejected":folder.join("rejected.json").is_file(),"checks":records}));
        }
    }
    Ok(result)
}

pub fn evidence(s: &Value) -> Result<Value> {
    const REVIEW: &str = "reviewers reports_hash verdict issues deviations";
    const CHECK: &str = "exit reason required sha256 report_sha256 test_id test_hash test_sha256";
    let rows = s["journal"].as_array().ok_or("invalid_journal")?;
    let mut reviews = Vec::new();
    let mut deviations = Vec::new();
    for row in rows.iter().filter(|r| {
        matches!(r["type"].as_str(), Some("review" | "spec_review")) && r.get("evidence").is_some()
    }) {
        let mut review = view::select(&row["evidence"], REVIEW);
        review["revision"] = row["revision"].clone();
        if let Some(notes) = review["deviations"].as_array() {
            deviations.extend_from_slice(notes);
        }
        reviews.push(review);
    }
    let last = rows
        .iter()
        .rev()
        .find(|r| r["type"] == "review")
        .unwrap_or(&Value::Null);
    let review = &last["evidence"];
    let mut checks = json!({});
    if let Some(records) = s["last_checks"].as_object() {
        for (key, record) in records {
            checks[key] = view::select(record, CHECK);
        }
    }
    let files = if s["step"] == "review" {
        gate::files(s)?
    } else {
        review.get("changed_files").cloned().unwrap_or(json!([]))
    };
    let blockers = gate::blockers(s)?;
    let analysis = analysis::analyze(s)?;
    let plan = gate::sealed_plan(s).unwrap_or(json!({"mode":"unavailable"}));
    let mut out = view::select(
        s,
        "flow_id step revision snapshot diff_base spec_hash contract_hash",
    );
    let mut summary = view::select(review, REVIEW);
    if summary == json!({}) {
        summary = Value::Null;
    }
    let fields = json!({"blockers":blockers,"changed_files":files,"review_revision":last["revision"],
        "reviewed_snapshot":review["snapshot"],"red":view::select(&s["red_evidence"],CHECK),
        "optional_failures":view::optional_failures(s)?,"checks":checks,"attempts":history(s,rows)?,
        "matrix":matrix(s,false)?,"reviews":reviews,"review":summary,"deviations":deviations,
        "publication_plan":plan,"warnings":analysis["warnings"],"missing_local_count":analysis["missing_local"].as_array().unwrap().len(),
        "required_checks":analysis["required_checks"]});
    out.as_object_mut()
        .unwrap()
        .extend(fields.as_object().unwrap().clone());
    let status = if s["config"].get("task_budget").is_some() {
        budget::report(s)?
    } else {
        Value::Null
    };
    let note = if status["paused"] == true {
        Some(guidance::pause(&status))
    } else {
        guidance::current(s, &blockers)
    };
    if let Some(note) = note {
        if note["reason"] == "missing_checks" {
            out["missing_checks"] = rows.last().unwrap()["evidence"]["missing_checks"].clone();
        }
        out["diagnostic"] = note;
    }
    guidance::clean(&mut out);
    Ok(out)
}
