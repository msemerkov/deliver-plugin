//! Workflow rules. Only the event adapter can supply evidence or confirm a gate.
use crate::{guards, routes, state::field, view, Result};
use serde_json::{json, Value};
use std::collections::BTreeSet;

fn proof(s: &mut Value, e: &Value, key: &str) -> Result<()> {
    let p = &e["checks"][key];
    if p["reason"] != "expected_failure"
        || p["exit"] != 1
        || ["log", "sha256", "test_id", "test_hash"]
            .iter()
            .any(|k| p[*k].as_str().is_none_or(str::is_empty))
    {
        return Err("red_required".into());
    }
    s["red_evidence"]
        .as_object_mut()
        .ok_or("red_required")?
        .extend(p.as_object().unwrap().clone());
    Ok(())
}
fn remove(s: &mut Value, key: &str) {
    s.as_object_mut().unwrap().remove(key);
}
fn go(s: &mut Value, step: &str) {
    s["step"] = json!(step);
    if step.starts_with("gate_") {
        s["gates"][step] = json!("waiting")
    }
}
fn block(s: &mut Value, reason: &str) {
    go(s, "blocked");
    s["reason"] = json!(reason)
}
fn revoke(s: &mut Value, gate: &str) {
    s["gates"][gate] = json!("pending");
    remove(&mut s["approvals"], gate);
    if gate == "gate_a" {
        remove(s, "red_evidence")
    }
}
fn retry(s: &mut Value, owners: &Value) -> Result<()> {
    let mut unique = BTreeSet::new();
    for owner in owners.as_array().ok_or("invalid_owners")? {
        match owner.as_str() {
            Some(o @ ("tester" | "implementer" | "orchestrator")) => {
                unique.insert(o);
            }
            _ => return Err("invalid_owners".into()),
        }
    }
    if unique.is_empty() {
        return Err("invalid_owners".into());
    }
    s["owners"] = json!(unique);
    revoke(s, "gate_b");
    go(
        s,
        if s["owners"] == json!(["tester"]) {
            "tests"
        } else {
            "implement"
        },
    );
    Ok(())
}
fn limit(s: &mut Value, key: &str, success: bool) -> Result<bool> {
    let inc = |n: &Value| {
        n.as_u64()
            .unwrap_or(0)
            .checked_add(1)
            .ok_or("invalid_cycles")
    };
    s["cycles"][key] = json!(inc(&s["cycles"][key])?);
    let count = if success {
        0
    } else {
        inc(&s["failures"][key])?
    };
    s["failures"][key] = json!(count);
    if count >= 3 {
        block(s, &format!("{key}_limit"))
    }
    Ok(count >= 3)
}
fn review(s: &mut Value, step: &str, e: &Value) -> Result<()> {
    let roles = e["reviewers"].as_array().ok_or("reviewer_missing")?;
    if view::reviewers(step, s["class"] == "major")
        .iter()
        .any(|r| !roles.iter().any(|v| v == *r))
    {
        return Err("reviewer_missing".into());
    }
    let pass = match e["verdict"].as_str() {
        Some("NO_OBJECTIONS") => true,
        Some("OBJECTIONS") => false,
        _ => return Err("invalid_verdict".into()),
    };
    let spec = step == "spec_review";
    if limit(s, if spec { "spec_review" } else { "code_review" }, pass)? {
        return Ok(());
    }
    if pass {
        go(s, if spec { "gate_a" } else { "gate_b" })
    } else if spec {
        go(s, "spec")
    } else {
        retry(s, e.get("owners").unwrap_or(&json!(["orchestrator"])))?
    }
    Ok(())
}
fn invalidate(s: &mut Value, step: &str, e: &Value, seq: &[&str]) -> Result<()> {
    if !s["publication"].is_null() && s["publication"] != json!({}) {
        return Err("publication_requires_reconciliation".into());
    }
    let spec_changed = s["spec_hash"] != e["spec_hash"];
    if s["route"] == "light" && spec_changed {
        return Err("new_intake_required".into());
    }
    let step = if step == "tests" && !seq.contains(&step) {
        "implement"
    } else {
        step
    };
    let index = seq
        .iter()
        .position(|k| *k == step)
        .ok_or("unexpected_event")?;
    revoke(s, "gate_b");
    remove(s, "owners");
    if seq.contains(&"gate_contract") && s["contract_hash"] != e["contract_hash"] {
        revoke(s, "gate_contract");
        revoke(s, "gate_a");
        go(s, "contract");
    } else if matches!(
        step,
        "spike" | "gate_spike" | "contract" | "gate_contract" | "spec"
    ) {
        go(s, step.trim_start_matches("gate_"))
    } else if seq.contains(&"gate_a") && (seq[index..].contains(&"gate_a") || spec_changed) {
        revoke(s, "gate_a");
        go(s, "spec")
    } else if seq[..=index].contains(&"green") {
        go(s, "green")
    } else if seq.contains(&"red") {
        remove(s, "red_evidence");
        go(s, "red")
    } else {
        go(s, "implement")
    }
    Ok(())
}
fn ci(s: &mut Value, e: &Value, fix: bool) -> Result<()> {
    if !fix && (s["pushed_sha"].as_str().is_none_or(str::is_empty) || s["pushed_sha"] != e["sha"]) {
        return Err("stale_ci".into());
    }
    remove(s, "failure_kind");
    let status = if fix {
        "failed"
    } else {
        e["status"].as_str().ok_or("invalid_ci_status")?
    };
    match status {
        "success" => go(s, "done"),
        "failed" => {
            let failure = if fix {
                Some("code")
            } else {
                e["failure_kind"].as_str()
            };
            if let Some(k) = failure.filter(|v| !v.is_empty()) {
                s["failure_kind"] = json!(k)
            }
            if !matches!(failure, Some("infrastructure" | "flaky" | "unknown")) {
                if s["follow_up"] == true {
                    block(s, "pipeline_failed")
                } else {
                    s["follow_up"] = json!(true);
                    // Clear write intents for the next attempt, but keep the
                    // repository bound while resume can restore the old PR.
                    if let Some(binding) = s["publication"].get("binding") {
                        s["ci_origin"] = binding[5].clone();
                    }
                    remove(s, "publication");
                    retry(s, &json!(["implementer"]))?
                }
            }
        }
        "pending" | "running" | "timeout" | "manual" | "canceled" | "skipped" | "error" => (),
        _ => return Err("invalid_ci_status".into()),
    }
    s["ci_status"] = json!(status);
    Ok(())
}

pub fn apply(s: &mut Value, step: &str, kind: &str, e: &Value) -> Result<()> {
    if !view::expected(step, s["ci_status"] == "failed").contains(&kind) {
        return Err("unexpected_event".into());
    }
    if kind == "abort" {
        go(s, "aborted");
        return Ok(());
    }
    let seq = routes::steps(field(s, "route")?, field(s, "spec_order")?)?;
    for key in ["snapshot", "spec_hash", "base"] {
        if e[key].as_str().is_none_or(str::is_empty) {
            return Err(format!("missing_{key}"));
        }
    }
    if s["diff_base"] != e["base"] {
        return Err("stale_base".into());
    }
    if !s["gates"].is_object()
        || !s["approvals"].is_object()
        || !s["cycles"].is_object()
        || s.get("failures").is_some_and(|v| !v.is_object())
    {
        return Err("invalid_state".into());
    }
    if matches!(
        step,
        "implement" | "tests" | "green" | "review" | "gate_b" | "publish"
    ) {
        guards::require_red(
            s,
            kind != "invalidate" && matches!(step, "review" | "gate_b" | "publish"),
        )?;
        if matches!(step, "review" | "gate_b") && kind != "invalidate" {
            guards::require_green(s)?
        }
        if seq.contains(&"gate_a") {
            guards::require(s, "gate_a", &["spec_hash", "flow_id"])?
        }
    }
    if seq.contains(&"gate_spike") && !matches!(step, "spike" | "gate_spike" | "ci") {
        guards::require(s, "gate_spike", &["flow_id"])?
    }
    if kind == "invalidate" {
        invalidate(s, step, e, &seq)?
    } else {
        if (step.starts_with("gate_") || matches!(step, "spec_review" | "review" | "publish"))
            && s["snapshot"] != e["snapshot"]
        {
            return Err("stale_snapshot".into());
        }
        if !matches!(step, "spike" | "contract" | "spec" | "ci") && s["spec_hash"] != e["spec_hash"]
        {
            return Err("stale_spec".into());
        }
        if seq.contains(&"gate_contract") && !matches!(step, "contract" | "ci") {
            if s["contract_hash"] != e["contract_hash"] {
                return Err("stale_contract".into());
            }
            if step != "gate_contract" {
                guards::require(s, "gate_contract", &["contract_hash"])?
            }
        }
        if step == "red" && seq.contains(&"gate_a") {
            guards::require(s, "gate_a", &["spec_hash"])?
        }
        let index = || {
            seq.iter()
                .position(|k| *k == step)
                .ok_or("unexpected_event")
        };
        match kind {
            "approve" | "reject" => {
                if e["trusted"] != true || e["gate"] != step || e["flow_id"] != s["flow_id"] {
                    return Err("untrusted_decision".into());
                }
                if kind == "reject" {
                    revoke(s, step);
                    if step == "gate_b" {
                        retry(s, &json!(["orchestrator"]))?
                    } else {
                        go(s, seq[index()? - if step == "gate_a" { 2 } else { 1 }])
                    }
                } else {
                    s["gates"][step] = json!("approved");
                    s["approvals"][step] =
                        view::select(s, "snapshot spec_hash contract_hash diff_base flow_id");
                    go(s, seq[index()? + 1])
                }
            }
            "review" | "spec_review" => review(s, step, e)?,
            "green" => {
                let pass = e["passed"].as_bool().ok_or("missing_check_result")?;
                if s["mode"] == "enforce" {
                    if e["checks"].get("recheck").is_some() {
                        proof(s, e, "recheck")?
                    }
                    s["last_checks"] = e["checks"].clone();
                    if pass {
                        guards::require_red(s, true)?;
                        guards::require_green(s)?
                    }
                }
                if !limit(s, "green_loop", pass)? {
                    if pass {
                        go(s, "review")
                    } else {
                        retry(s, &json!([e.get("owner").unwrap_or(&json!("implementer"))]))?
                    }
                }
            }
            "published" => {
                guards::authorize(s, e)?;
                if e["pushed_sha"].as_str().is_none_or(str::is_empty)
                    || e["mr_id"].is_null()
                    || e["mr_id"] == ""
                    || e["mr_id"] == 0
                {
                    return Err("missing_publication".into());
                }
                s["pushed_sha"] = e["pushed_sha"].clone();
                s["mr_id"] = json!(e["mr_id"]
                    .as_str()
                    .map(str::to_owned)
                    .unwrap_or_else(|| e["mr_id"].to_string()));
                for k in ["previous_ci", "ci_status", "failure_kind"] {
                    remove(s, k)
                }
                go(s, "ci")
            }
            "ci" | "fix_ci" => ci(s, e, kind == "fix_ci")?,
            "implement" | "tests" if s.get("owners").is_some() => {
                let tester = step == "implement"
                    && s["owners"]
                        .as_array()
                        .is_some_and(|a| a.iter().any(|o| o == "tester"));
                remove(s, "owners");
                if tester {
                    s["owners"] = json!(["tester"]);
                    go(s, "tests")
                } else {
                    go(s, "green")
                }
            }
            _ => {
                if kind == "red" {
                    if e["expected_failure"] != true {
                        return Err("red_required".into());
                    }
                    s["red_evidence"] = json!({"snapshot":e["snapshot"],"flow_id":s["flow_id"],"diff_base":e["base"],"spec_hash":e["spec_hash"]});
                    if s["mode"] == "enforce" {
                        proof(s, e, "test")?
                    }
                }
                go(s, seq[index()? + 1])
            }
        }
    }
    if step != "ci" {
        for key in ["snapshot", "spec_hash", "contract_hash"] {
            s[key] = e[key].clone()
        }
    }
    Ok(())
}
