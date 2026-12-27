use crate::{analysis, budget, chat, gate, guidance, state::field, workspace, Result};
use serde_json::{json, Value};
use std::path::Path;

pub fn select(s: &Value, keys: &str) -> Value {
    let mut out = json!({});
    for k in keys.split_whitespace() {
        if let Some(v) = s.get(k) {
            out[k] = v.clone();
        }
    }
    out
}

pub fn reviewers(step: &str, major: bool) -> Vec<&'static str> {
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

pub fn expected(step: &str, failed: bool) -> Vec<&str> {
    match step {
        "done" | "aborted" => vec![],
        "blocked" => vec!["abort"],
        "ci" if failed => vec!["ci", "abort", "fix_ci"],
        "ci" => vec!["ci", "abort"],
        "gate_a" | "gate_spike" | "gate_contract" | "gate_b" => {
            vec!["approve", "reject", "invalidate", "abort"]
        }
        "publish" => vec!["published", "invalidate", "abort"],
        _ => vec![step, "invalidate", "abort"],
    }
}

pub fn instructions(s: &Value, root: &Path, actions: &[&str], out: &Value) -> Result<Value> {
    let step = field(s, "step")?;
    let table: Value = serde_json::from_str(include_str!("steps.json")).unwrap();
    let row = &table[step];
    let mut goal = row[0].as_str().ok_or("unsupported_step")?.to_owned();
    let mut file = row[1][0].as_str().ok_or("unsupported_step")?;
    let mut section = row[1][1].as_str().ok_or("unsupported_step")?;
    let mut proof = row[2].clone();
    let mut roles = vec!["orchestrator"];
    match step {
        _ if out["task_budget"]["paused"] == true => {
            goal = "Stop and resolve the budget pause with the operator.".into();
            file = "recovery.md";
            section = "Task budget";
            roles = vec!["operator"];
            proof = json!(["task_budget"]);
        }
        _ if out["evidence_blockers"] == json!(["workspace_unavailable"]) => {
            goal = "Pause and verify access to both checkouts.".into();
            file = "recovery.md";
            section = "Stop";
            roles = vec!["operator"];
            proof = json!(["evidence_blockers"]);
        }
        _ if out["evidence_blockers"] == json!(["main_confirmation_required"]) => {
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
        "gate_a" | "gate_contract" | "gate_spike" | "gate_b" => {
            if out.get("evidence_blockers").is_some() {
                goal = "Resolve the evidence blockers before requesting approval.".into();
                proof = json!(["evidence_blockers"]);
            } else {
                roles = vec!["operator"];
            }
        }
        "publish" if out["auto_publish"] == true => {
            goal = "Use ship for the authorized plan and follow CI.".into()
        }
        "publish" => roles = vec!["operator"],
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

pub fn matrix(s: &Value, rows: &[Value]) -> Result<Option<Value>> {
    let Some((index, event)) = rows
        .iter()
        .enumerate()
        .rev()
        .find(|(_, r)| r["type"] == "green")
    else {
        return Ok(None);
    };
    let proof = &event["evidence"];
    let Some(data) = proof
        .get("matrix")
        .filter(|v| v.as_object().is_some_and(|o| !o.is_empty()))
    else {
        return Ok(None);
    };
    let current = proof["passed"] == true
        && event["next_step"] == "review"
        && matches!(
            s["step"].as_str(),
            Some("review" | "gate_b" | "publish" | "ci" | "done")
        )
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

pub fn next(s: &Value, root: &Path, compact: bool) -> Result<Value> {
    project(s, root, compact, None)
}

pub fn actions<'a>(s: &'a Value, out: &mut Value) -> Result<(Vec<&'a str>, bool)> {
    let step = field(s, "step")?;
    let enforce = s["mode"] == "enforce";
    if enforce {
        out["evidence"] = json!("deliver-engine evidence");
    }
    let mut actions = expected(step, s["ci_status"] == "failed");
    let mut blockers = Vec::new();
    if enforce && step == "gate_b" {
        blockers = gate::blockers(s)?;
        if !blockers.is_empty() {
            actions.retain(|a| *a != "approve");
            out["reason"] = json!("incomplete_gate_evidence");
        }
    } else if workspace::interactive(s) {
        match workspace::main_changed(s) {
            Ok(false) => (),
            Ok(true) => blockers.push("main_confirmation_required".to_string()),
            Err(_) => blockers.push("workspace_unavailable".to_string()),
        }
    }
    let paused = workspace::interactive(s)
        && matches!(blockers.as_slice(),[x] if x=="main_confirmation_required" || x=="workspace_unavailable");
    if paused {
        actions.retain(|a| matches!(*a, "abort" | "ci"));
        out["reason"] = json!(blockers[0]);
    }
    if !blockers.is_empty() {
        out["evidence_blockers"] = json!(blockers);
    }
    if enforce {
        if let Some(note) = guidance::current(s, &blockers) {
            out["diagnostic"] = note;
        }
    }
    Ok((actions, paused))
}

pub fn project(
    s: &Value,
    root: &Path,
    compact: bool,
    budget_status: Option<Value>,
) -> Result<Value> {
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
    let gates = matches!(step, "gate_a" | "gate_contract" | "gate_spike" | "gate_b");
    let enforce = s["mode"] == "enforce";
    let rows = s["journal"].as_array().ok_or("invalid_journal")?;
    let last = rows.last().ok_or("invalid_journal")?;
    let mut out=select(s,"flow_id revision mode host step route class spec_order snapshot spec_hash diff_base
        cycles owners legacy_step plugin_version pr_status merged_at delivery_status failure_kind previous_ci
        ci_status divergences mr_id pushed_sha publication reason gates last_checks");

    if out.get("reason").is_none() {
        out["reason"] = json!(if gates { "awaiting_operator" } else { "ok" });
    }
    out["reports"] = json!({});
    if enforce {
        if let Some(summary) = matrix(s, rows)? {
            out["matrix"] = summary;
        }
    }
    let (mut actions, paused) = actions(s, &mut out)?;
    if s["config"].get("task_budget").is_some() {
        let status = match budget_status {
            Some(v) => v,
            None => budget::report(s)?,
        };
        if status["paused"] == true {
            actions = vec!["abort"];
            out["reason"] = json!("task_budget_paused");
            out["decision"] = json!("refresh usage, extend-budget or abort");
            out["diagnostic"] = guidance::pause(&status);
        }
        out["task_budget"] = status;
    }
    out["expected"] = json!(actions);
    let failures = optional_failures(s)?;
    if !failures.is_empty() {
        out["optional_failures"] = json!(failures);
    }
    if !paused && out["task_budget"]["paused"] != true {
        if rev == 0 && s.get("local_checks").is_some() && out.get("diagnostic").is_none() {
            out["local_checks"] = s["local_checks"].clone();
        }
        if matches!(step, "review" | "spec_review") {
            for role in reviewers(step, s["class"] == "major") {
                out["reports"][role] =
                    json!(format!(".agents/deliver/reports/{flow}-{rev}-{role}.json"));
            }
            out["report_fields"] = select(s, "flow_id revision snapshot spec_hash diff_base");
        }
        if step != "gate_b" || out.get("evidence_blockers").is_none() {
            if step == "gate_b" {
                out["analysis"] = analysis::analyze(s)?;
            }
            if matches!(last["type"].as_str(), Some("ci" | "sync_ci")) {
                for key in ["missing_checks", "failure_evidence", "candidate_since"] {
                    if let Some(v) = last["evidence"].get(key) {
                        out[key] = v.clone();
                    }
                }
            }
            if step == "gate_b" && s["config"]["auto_publish"] == true {
                out["publication_plan"] = gate::plan(s)?;
            }
            if step == "publish" {
                out["auto_publish"] = json!(s.get("claim").is_some() || chat::authorized(s)?);
            }
            if gates && enforce && s.get("claim").is_none() {
                chat::offer(s, root, &mut out)?;
            }
        }
    }
    if out.get("diagnostic").is_some() && (!paused || out["task_budget"]["paused"] == true) {
        guidance::clean(&mut out);
    }
    out["instructions"] = instructions(s, root, &actions, &out)?;
    if s.get("claim").is_some() {
        out["claim_id"] = s["claim"]["claim_id"].clone();
        if let (Some(repo), Some(id)) = (crate::ready::repository(), s["mr_id"].as_str()) {
            out["pr_url"] = json!(format!("https://github.com/{repo}/pull/{id}"))
        }
        if gates || matches!(step, "publish" | "ci" | "done" | "blocked") {
            let action = if gates {
                "ready decide"
            } else if matches!(step, "publish" | "ci") {
                "ship"
            } else if step == "blocked" {
                "ready block"
            } else {
                "ready status"
            };
            out["reason"] = json!("policy_flow");
            out["expected"] = json!([action]);
            out["instructions"] = json!({"goal":action,"actions":[action],"required_roles":["orchestrator"],"required_evidence":[],"path":root.join("skills/deliver/references/ready.md"),"section":"Decisions"});
        }
    }
    Ok(if compact {
        compact_view(&out, gates)
    } else {
        out
    })
}

// Project the already sanitized view. Never read unfiltered state here.
pub fn compact_view(view: &Value, gates: bool) -> Value {
    let mut result=select(view,"instructions diagnostic claim_id pr_url flow_id step revision route mode reason expected owners
        evidence evidence_blockers matrix task_budget decision last_checks reports report_fields
        ci_status pr_status delivery_status mr_id pushed_sha missing_checks candidate_since failure_kind
        failure_evidence merged_at auto_publish chat_replies chat_binding chat_prompts publication_plan
        analysis gates divergences optional_failures previous_ci");
    let map = result.as_object_mut().unwrap();
    map.retain(|k, v| {
        k == "expected"
            || !(v.as_object().is_some_and(|o| o.is_empty())
                || v.as_array().is_some_and(|a| a.is_empty()))
    });
    if let Some(checks) = view
        .get("local_checks")
        .filter(|_| view.get("expected").is_some())
    {
        map.insert("local_checks".into(), checks.clone());
    }
    if gates {
        for k in ["snapshot", "spec_hash", "diff_base", "cycles"] {
            if let Some(v) = view.get(k) {
                map.insert(k.into(), v.clone());
            }
        }
    }
    if let Some(intent) = view["publication"]
        .get("intent")
        .filter(|v| !v.is_null() && **v != json!({}))
    {
        map.insert("pending_write".into(), intent.clone());
    }
    result
}

pub fn optional_failures(s: &Value) -> Result<Vec<&str>> {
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
    Ok(failures)
}
