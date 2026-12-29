//! Build a role-specific brief from an allowlist of state fields.
use crate::{
    chat,
    context::{artifact, Options},
    guards,
    state::field,
    storage::atomic,
    view::{self, select},
    workspace, Result,
};
use serde_json::{json, Value};
use std::path::{Path, PathBuf};

fn absolute(name: &str) -> Result<PathBuf> {
    std::path::absolute(workspace::safe_relative(name)?).map_err(|e| e.to_string())
}

fn worker(s: &Value, root: &Path, agent: &str, reviewer: bool) -> Result<Value> {
    let step = field(s, "step")?;
    let table: Value = serde_json::from_str(include_str!("steps.json")).unwrap();
    let (goal, proof) = match (step, agent) {
        ("implement", "deliver-implementer") => (
            table[step][0].as_str().unwrap().to_owned(),
            json!(["product_diff"]),
        ),
        ("tests" | "red", "deliver-tester") => {
            let goal = if step == "red" {
                "Write the regression test and identify its intended assertion failure."
            } else {
                table[step][0].as_str().unwrap()
            };
            (goal.into(), json!(["test_diff", "test_ids"]))
        }
        _ if reviewer => (
            "Review the assigned scope independently and write only your own JSON report."
                .to_string(),
            json!(["report_path", "report_fields", "verdict", "issues"]),
        ),
        _ => return Err("role_not_allowed_at_step".into()),
    };
    if !reviewer {
        guards::writer_scopes(&s["config"])?
    }
    let now = workspace::inspect(s)?;
    if let Err(reason) = guards::validate(s, &now) {
        if step != "red" || agent != "deliver-tester" || !reason.starts_with("outside_scope:") {
            return Err(reason);
        }
        guards::guard(s, &now, "red")?;
        match crate::checks::retry_tests(s, &now) {
            Err(why) if why == "red_attempt_missing" => return Err(reason),
            result => result?,
        }
        let binding = workspace::evidence(s, &now)?;
        if binding["spec_hash"] != s["spec_hash"] || binding["contract_hash"] != s["contract_hash"]
        {
            return Err("stale_evidence".into());
        }
    }
    Ok(
        json!({"goal":goal,"path":root.join(format!("agents/{agent}.md")),"required_roles":[agent],"required_evidence":proof,"actions":[]}),
    )
}

fn report(s: &Value, rev: u64, agent: &str) -> Result<PathBuf> {
    let flow = field(s, "flow_id")?;
    absolute(&format!(
        ".agents/deliver/reports/{flow}-{rev}-{agent}.json"
    ))
}

fn review(s: &Value, out: &mut Value, root: &Path, agent: &str, fields: Value) -> Result<()> {
    out["report_path"] = json!(report(
        s,
        s["revision"].as_u64().ok_or("invalid_journal")?,
        agent
    )?);
    out["report_fields"] = fields;
    let spec = s["step"] == "spec_review";
    if spec {
        out["mode"] = s["config"]
            .get("spec_mode")
            .cloned()
            .unwrap_or(json!("lightweight"));
        if out["mode"] == "lightweight" {
            out["template_path"] = json!(root.join("skills/deliver/templates/spec.md"))
        }
    } else if agent == "deliver-correctness-reviewer" {
        out["review_scope"] = json!(if s["class"] == "major" {
            "correctness-only"
        } else {
            "combined"
        });
    }
    if let Some(prior) = s["journal"]
        .as_array()
        .unwrap()
        .iter()
        .rev()
        .find(|r| r["type"] == s["step"])
    {
        let rev = prior["revision"]
            .as_u64()
            .and_then(|n| n.checked_sub(1))
            .ok_or("invalid_journal")?;
        let name = if spec {
            format!("spec-snapshot-{}.md", s["cycles"]["spec_review"])
        } else {
            format!("diff-snapshot-{}.patch", s["cycles"]["code_review"])
        };
        for (key, path) in [
            ("prior_report_path", report(s, rev, agent)?),
            (
                "prior_snapshot_path",
                absolute(&format!(".agents/deliver/{name}"))?,
            ),
        ] {
            if path.is_file() {
                out[key] = json!(path)
            } else {
                out["warnings"]
                    .as_array_mut()
                    .unwrap()
                    .push(json!(format!("missing_{key}")))
            }
        }
    }
    Ok(())
}

fn orchestrator(s: &Value, out: &mut Value, root: &Path, roles: &[&str]) -> Result<()> {
    out["role_path"] = json!(root.join("skills/deliver/SKILL.md"));
    let (actions, _) = view::actions(s, out)?;
    out["expected"] = json!(actions);
    if let Some(claim) = s.get("claim") {
        out["claim"] = claim.clone()
    } else {
        out["state_path"] = json!(absolute(".agents/deliver/state.json")?);
    }
    out["owners"] = s.get("owners").cloned().unwrap_or(json!([]));
    out["reports"] = json!({});
    for agent in roles {
        out["reports"][*agent] = json!(report(
            s,
            s["revision"].as_u64().ok_or("invalid_journal")?,
            agent
        )?)
    }
    for k in [
        "gates",
        "cycles",
        "mr_id",
        "pushed_sha",
        "ci_status",
        "pr_status",
        "delivery_status",
        "reason",
    ] {
        if let Some(v) = s.get(k) {
            out[k] = v.clone()
        }
    }
    out["auto_publish"] = json!(chat::authorized(s)?);
    out["instructions"] = view::instructions(s, root, &actions, out)?;
    out.as_object_mut().unwrap().remove("auto_publish");
    Ok(())
}

fn startup(out: &mut Value, lead: bool) -> Result<u64> {
    let mut bytes = 0u64;
    let mut missing = false;
    let mut paths = vec![&out["role_path"], &out["profile_path"]];
    paths.extend(out["spec_paths"].as_array().unwrap());
    paths.extend(out["contract_paths"].as_array().unwrap());
    if lead {
        paths.push(&out["instructions"]["path"])
    }
    for path in paths {
        match Path::new(path.as_str().ok_or("invalid_path")?).metadata() {
            Ok(m) if m.is_file() => {
                bytes = bytes.checked_add(m.len()).ok_or("invalid_context_budget")?
            }
            _ => missing = true,
        }
    }
    if missing {
        out["warnings"]
            .as_array_mut()
            .unwrap()
            .push(json!("missing_startup_files"))
    }
    Ok(bytes)
}

pub fn brief(s: &Value, root: &Path, role: &str, opt: &Options, compact: bool) -> Result<Value> {
    let agent = format!("deliver-{role}");
    let step = field(s, "step")?;
    let roles = if matches!(step, "spec_review" | "review") {
        view::reviewers(step, s["class"] == "major")
    } else {
        vec![]
    };
    let reviewer = roles.contains(&agent.as_str()) && role != "spec-linter";
    let fields = select(s, "flow_id revision snapshot spec_hash diff_base");
    let mut out = fields.clone();
    let lead = role == "orchestrator";
    if !lead {
        out["instructions"] = worker(s, root, &agent, reviewer)?;
        out["role_path"] = out["instructions"]["path"].clone();
    }
    let path = artifact(&format!(
        "{}-{}-{role}.json",
        field(s, "flow_id")?,
        s["revision"].as_u64().ok_or("invalid_journal")?
    ))?;
    let mut pointer = select(s, "worktree flow_id revision");
    pointer["handoff_path"] = json!(absolute(path.to_str().ok_or("unsafe_path")?)?);
    out["pointer"] = pointer;
    out["role"] = json!(role);
    out["fork_turns"] = json!("none");
    for k in ["step", "branch", "route", "spec_order"] {
        out[k] = s[k].clone()
    }
    out["profile_path"] = json!(absolute(".agents/deliver/profile.md")?);
    out["warnings"] = json!([]);
    for k in ["specs", "contracts", "product", "tests"] {
        let mut paths = Vec::new();
        if let Some(list) = s["config"].get(k) {
            for p in list.as_array().ok_or("invalid_paths")? {
                paths.push(absolute(p.as_str().ok_or("unsafe_path")?)?)
            }
        }
        out[format!("{}_paths", k.trim_end_matches('s'))] = json!(paths);
    }
    out["scope_paths"] = match role {
        "tester" => out["test_paths"].clone(),
        "implementer" => out["product_paths"].clone(),
        "spec-reviewer" => out["spec_paths"].clone(),
        _ => Value::Array(
            out["product_paths"]
                .as_array()
                .unwrap()
                .iter()
                .chain(out["test_paths"].as_array().unwrap())
                .cloned()
                .collect(),
        ),
    };
    out["tests_readonly"] = json!(role != "tester");
    if lead {
        orchestrator(s, &mut out, root, &roles)?
    }
    if role == "tester" {
        out["mode"] = json!(if step == "red" { "red" } else { "standard" })
    }
    if reviewer {
        review(s, &mut out, root, &agent, fields)?
    }
    out["checks"] = json!({});
    if let Some(checks) = s["last_checks"].as_object() {
        for (name, item) in checks {
            out["checks"][name] = json!({"exit":item["exit"],"log":absolute(field(item,"log")?)?,"required":item.get("required").unwrap_or(&Value::Bool(true)),"reason":item["reason"]});
        }
    }
    let bytes = startup(&mut out, lead)?;
    opt.estimate(&mut out, if lead { 60000 } else { 40000 }, bytes)?;
    atomic(&path, &out)?;
    Ok(if compact {
        select(
            &out,
            "pointer step role instructions expected diagnostic context_budget warnings",
        )
    } else {
        out
    })
}
