use crate::{state::field, workspace, Result};
use serde_json::{json, Value};
use std::path::Path;

fn select(s: &Value, keys: &str) -> Value {
    let mut out = json!({});
    for k in keys.split_whitespace() {
        if let Some(v) = s.get(k) {
            out[k] = v.clone();
        }
    }
    out
}

fn reviewers(step: &str, major: bool) -> Vec<&'static str> {
    let (one, two) = if step == "spec_review" {
        ("deliver-spec-linter", "deliver-spec-reviewer")
    } else {
        ("deliver-correctness-reviewer", "deliver-code-reviewer")
    };
    if major {
        vec![one, two]
    } else {
        vec![one]
    }
}

fn expected(step: &str, failed: bool) -> Vec<&str> {
    match step {
        "done" | "aborted" => vec![],
        "blocked" => vec!["abort"],
        "ci" if failed => vec!["ci", "abort", "fix_ci"],
        "ci" => vec!["ci", "abort"],
        "gate_a" | "gate_spike" | "gate_contract" => {
            vec!["approve", "reject", "invalidate", "abort"]
        }
        _ => vec![step, "invalidate", "abort"],
    }
}

fn instructions(s: &Value, root: &Path, actions: &[&str], paused: bool) -> Result<Value> {
    let step = field(s, "step")?;
    let table: Value = serde_json::from_str(include_str!("steps.json")).unwrap();
    let row = &table[step];
    let mut goal = row[0].as_str().ok_or("unsupported_step")?.to_owned();
    let mut file = row[1][0].as_str().ok_or("unsupported_step")?;
    let mut section = row[1][1].as_str().ok_or("unsupported_step")?;
    let mut proof = row[2].clone();
    let mut roles = vec!["orchestrator"];
    match step {
        _ if paused => {
            goal = "Pause and ask the operator to review the main checkout independently.".into();
            file = "recovery.md";
            section = "Stop";
            roles = vec!["operator"];
            proof = json!(["main_baseline"]);
        }
        "done" | "aborted" => roles.clear(),
        "blocked" => roles = vec!["operator"],
        _ if s["mode"] == "shadow" => {
            goal = "Simulate this transition without executing work.".into();
            roles.clear();
            proof = json!(["observation"]);
        }
        "gate_a" | "gate_contract" | "gate_spike" => roles = vec!["operator"],
        "implement" | "tests" | "red" => {
            if s["route"] != "light" {
                roles = vec![if step == "implement" {
                    "deliver-implementer"
                } else {
                    "deliver-tester"
                }];
            }
            if s["owners"].as_array().is_some_and(|o| !o.is_empty()) {
                goal.insert_str(0, "Address the assigned corrections. ");
            }
        }
        "review" | "spec_review" => {
            roles = reviewers(step, s["class"] == "major");
            let counter = if step == "review" {
                "code_review"
            } else {
                "spec_review"
            };
            if s["cycles"][counter].as_u64().unwrap_or_default() > 0 {
                goal.push_str(
                    " Compare prior findings and inspect all changes since the last review.",
                );
            }
        }
        "green" => {
            roles = vec!["engine"];
            if s["spec_order"] == "tests-first" {
                proof
                    .as_array_mut()
                    .unwrap()
                    .push(json!("regression_passed"));
            }
        }
        "ci" if actions.contains(&"fix_ci") => {
            goal = "Diagnose the failed jobs before assigning any code fix.".into();
            section = "Diagnosis";
        }
        _ => {}
    }
    Ok(
        json!({"goal":goal,"path":root.join("skills/deliver/references").join(file),
              "section":section,"required_roles":roles,"required_evidence":proof,"actions":actions}),
    )
}

fn matrix(s: &Value, rows: &[Value]) -> Result<Option<Value>> {
    let Some((index, event)) = rows
        .iter()
        .enumerate()
        .rev()
        .find(|(_, r)| r["type"] == "green")
    else {
        return Ok(None);
    };
    let proof = &event["evidence"];
    let Some(data) = proof.get("matrix").filter(|v| v.is_object()) else {
        return Ok(None);
    };
    let current = proof["passed"] == true
        && event["next_step"] == "review"
        && matches!(s["step"].as_str(), Some("review" | "ci" | "done"))
        && rows[index + 1..].iter().all(|r| {
            matches!(
                r["type"].as_str(),
                Some("main_baseline" | "review" | "approve" | "published" | "ci" | "sync_ci")
            )
        })
        && workspace::evidence_matches(s, proof).unwrap_or(false);
    if !current {
        return Ok(Some(
            json!({"status":"stale","green_revision":index,"covered":[],"uncovered":[],"requirements":[]}),
        ));
    }
    let requirements = data["requirements"].as_array().ok_or("invalid_matrix")?;
    let ids = |status: &str| {
        requirements
            .iter()
            .filter(|r| r["status"] == status)
            .map(|r| r["id"].clone())
            .collect::<Vec<_>>()
    };
    Ok(Some(
        json!({"status":"current","green_revision":index,"covered":ids("covered"),"uncovered":ids("uncovered")}),
    ))
}

pub fn next(s: &Value, root: &Path) -> Result<Value> {
    let step = field(s, "step")?;
    let flow = field(s, "flow_id")?;
    if flow.is_empty()
        || !flow
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
    {
        return Err("invalid_flow_id".into());
    }
    let rev = s["revision"].as_u64().ok_or("invalid_journal")?;
    let gates = matches!(step, "gate_a" | "gate_contract" | "gate_spike");
    let enforce = s["mode"] == "enforce";
    let rows = s["journal"].as_array().ok_or("invalid_journal")?;
    let last = rows.last().ok_or("invalid_journal")?;
    // Refuse to infer permissions from the step alone when 2.8 needs
    // external evidence, a budget sample or a host-specific decision.
    if matches!(step, "gate_b" | "publish") {
        return Err("unsupported_publication_step".into());
    }
    if s["config"].get("task_budget").is_some() {
        return Err("unsupported_task_budget".into());
    }
    if gates
        && enforce
        && s["config"]["terminal_only"] != true
        && matches!(s["host"].as_str(), Some("codex" | "claude"))
        && s["session_id"].as_str().is_some_and(|x| !x.is_empty())
    {
        return Err("unsupported_chat_gate".into());
    }
    if enforce
        && matches!(step, "green" | "red")
        && Path::new(".agents/deliver/checks")
            .join(flow)
            .join(rev.to_string())
            .try_exists()
            .unwrap_or(true)
    {
        return Err("unsupported_check_attempt".into());
    }
    let mut out=select(s,"flow_id revision mode host step route class spec_order snapshot spec_hash diff_base
        cycles owners legacy_step plugin_version pr_status merged_at delivery_status failure_kind previous_ci
        ci_status divergences mr_id pushed_sha publication reason gates last_checks");
    let mut actions = expected(step, s["ci_status"] == "failed");
    if out.get("reason").is_none() {
        out["reason"] = json!(if gates { "awaiting_operator" } else { "ok" });
    }
    out["reports"] = json!({});
    if enforce {
        out["evidence"] = json!("deliver-engine evidence");
        if let Some(summary) = matrix(s, rows)? {
            out["matrix"] = summary;
        }
    }
    let paused = workspace::interactive(s) && workspace::main_changed(s)?;
    if paused {
        actions.retain(|a| matches!(*a, "abort" | "ci"));
        out["reason"] = json!("main_confirmation_required");
        out["evidence_blockers"] = json!(["main_confirmation_required"]);
        out["diagnostic"] = json!({"reason":"main_confirmation_required","next_action":"review-main",
            "evidence":"deliver-engine evidence","hint":"Preserve edits. Read the current flow and revision with next. Ask the operator to verify the new snapshot in a terminal with deliver-engine review-main --flow FLOW --rev REV."});
    }
    out["expected"] = json!(actions);
    out["instructions"] = instructions(s, root, &actions, paused)?;
    let mut failures = Vec::new();
    if let Some(checks) = s["local_checks"].as_array() {
        for check in checks {
            let id = field(check, "id")?;
            if check["required"] == false
                && s["last_checks"]
                    .get(id)
                    .is_some_and(|v| v["reason"] != "passed")
            {
                failures.push(id);
            }
        }
    }
    if !failures.is_empty() {
        out["optional_failures"] = json!(failures);
    }
    if paused {
        return Ok(out);
    }
    if rev == 0 && s.get("local_checks").is_some() {
        out["local_checks"] = s["local_checks"].clone();
    }
    if matches!(step, "review" | "spec_review") {
        for role in reviewers(step, s["class"] == "major") {
            out["reports"][role] =
                json!(format!(".agents/deliver/reports/{flow}-{rev}-{role}.json"));
        }
        out["report_fields"] = select(s, "flow_id revision snapshot spec_hash diff_base");
    }
    if matches!(last["type"].as_str(), Some("ci" | "sync_ci")) {
        if last["evidence"].get("missing_checks").is_some() {
            return Err("unsupported_ci_diagnostic".into());
        }
        for key in ["failure_evidence", "candidate_since"] {
            if let Some(v) = last["evidence"].get(key) {
                out[key] = v.clone();
            }
        }
    }
    Ok(out)
}
