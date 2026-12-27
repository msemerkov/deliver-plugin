//! Intake validation. Treat all check commands as data.
use crate::{gate, guards, profile::printable, workspace, Result};
use regex::Regex;
use serde_json::Value;
use std::{collections::HashSet, path::Path, sync::LazyLock};

pub fn checks(c: &Value, required: bool, project: bool) -> Result<Vec<Value>> {
    if !project {
        for k in c.as_object().ok_or("invalid_config")?.keys() {
            if !matches!(
                k.as_str(),
                "build"
                    | "test"
                    | "coverage"
                    | "local_checks"
                    | "timeout"
                    | "expected_failure"
                    | "regression"
                    | "product"
                    | "tests"
                    | "specs"
                    | "contracts"
                    | "spec_mode"
                    | "task_budget"
                    | "required_checks"
                    | "failure_checks"
                    | "auto_publish"
                    | "auto_labels"
                    | "main_checkout"
                    | "labels"
                    | "message"
                    | "terminal_only"
                    | "notifications"
            ) {
                return Err(format!(
                    "unknown_config:{k}: use local_checks with id, argv, required"
                ));
            }
        }
    }
    static ID: LazyLock<Regex> = LazyLock::new(|| Regex::new("^[a-z][a-z0-9_-]{0,63}$").unwrap());
    let mut names = HashSet::new();
    let entries = gate::entries(c)?;
    for row in &entries {
        if !row.as_object().is_some_and(|o| {
            o.len() == 3
                && ["id", "argv", "required"]
                    .iter()
                    .all(|k| o.contains_key(*k))
        }) {
            return Err("invalid_local_check: expected id, argv, required".into());
        }
        let id = row["id"].as_str().ok_or("invalid_local_check")?;
        if !ID.is_match(id) || matches!(id, "rejected" | "recheck") || !row["required"].is_boolean()
        {
            return Err("invalid_local_check".into());
        }
        if !names.insert(id) {
            return Err(format!("duplicate_local_check:{id}"));
        }
        if !row["argv"].as_array().is_some_and(|a| {
            a.first()
                .and_then(Value::as_str)
                .is_some_and(|s| !s.trim().is_empty())
                && a.iter().all(|v| {
                    v.as_str()
                        .is_some_and(|s| !s.is_empty() && !s.contains('\0'))
                })
        }) {
            return Err(format!("invalid_command:{id}"));
        }
        if id == "test" && row["required"] == false {
            return Err("test_must_be_required".into());
        }
    }
    if required && !names.contains("test") {
        return Err("invalid_command:test".into());
    }
    Ok(entries)
}

fn name(s: &str) -> bool {
    !s.is_empty() && s.trim() == s && printable(s)
}
fn unique(v: &Value, valid: impl Fn(&str) -> bool) -> bool {
    let mut seen = HashSet::new();
    v.as_array().is_some_and(|a| {
        a.iter()
            .all(|item| item.as_str().is_some_and(|s| valid(s) && seen.insert(s)))
    })
}
pub fn ci(c: &Value) -> Result<()> {
    if c.get("required_checks").is_some_and(|v| !unique(v, name)) {
        return Err("invalid_required_checks".into());
    }
    if c.get("failure_checks").is_some_and(|v| {
        !v.as_object().is_some_and(|m| {
            m.iter().all(|(k, v)| {
                name(k) && matches!(v.as_str(), Some("flaky" | "code" | "infrastructure"))
            })
        })
    }) {
        return Err("invalid_failure_checks".into());
    }
    Ok(())
}
pub fn validate(c: &Value) -> Result<Vec<Value>> {
    if c["main_checkout"] == "isolated" {
        return Err("main_checkout_isolation_unavailable".into());
    }
    if c.get("main_checkout")
        .is_some_and(|v| v != "strict" && v != "interactive")
    {
        return Err("invalid_main_checkout".into());
    }
    for k in [
        "auto_publish",
        "terminal_only",
        "notifications",
        "auto_labels",
    ] {
        if c.get(k).is_some_and(|v| !v.is_boolean()) {
            return Err(format!("invalid_{k}"));
        }
    }
    if c["auto_publish"] == true
        && (c["terminal_only"] == true
            || !c["message"]
                .as_str()
                .is_some_and(|m| !m.trim().is_empty() && !m.contains('\0')))
    {
        return Err("invalid_auto_publication".into());
    }
    if c["auto_labels"] == true && c["auto_publish"] != true {
        return Err("auto_labels_requires_publication_plan".into());
    }
    if c.get("labels")
        .is_some_and(|v| !unique(v, |s| name(s) && !s.starts_with('-') && !s.contains(',')))
    {
        return Err("invalid_labels".into());
    }
    for k in ["product", "tests", "specs", "contracts"] {
        let required = matches!(k, "product" | "tests");
        if !required && c.get(k).is_none() {
            continue;
        }
        let paths = c[k]
            .as_array()
            .filter(|a| !required || !a.is_empty())
            .ok_or_else(|| format!("invalid_scope:{k}"))?;
        for v in paths {
            let p = v.as_str().ok_or("unsafe_path")?;
            let path = workspace::safe_relative(p)?;
            if [".agents/deliver", ".agents/worktrees", ".claude/worktrees"]
                .iter()
                .any(|d| path.starts_with(d))
                && !(k == "specs"
                    && matches!(p, ".agents/deliver/plan.md" | ".agents/deliver/spec.md"))
            {
                return Err("reserved_scope".into());
            }
        }
    }
    guards::writer_scopes(c)?;
    if c.get("timeout")
        .is_some_and(|v| v.as_u64().unwrap_or(0) == 0)
    {
        return Err("invalid_timeout".into());
    }
    if c.get("expected_failure").is_some_and(|v| !v.is_string()) {
        return Err("invalid_expected_failure".into());
    }
    let plan = checks(c, true, false)?;
    if let Some(limits) = c.get("task_budget") {
        validate_limits(limits)?;
    }
    Ok(plan)
}

pub fn validate_limits(limits: &Value) -> Result<()> {
    if !limits.as_object().is_some_and(|m| {
        !m.is_empty()
            && m.iter().all(|(k, v)| match k.as_str() {
                "cost_usd" => v.as_f64().is_some_and(|n| n > 0.0),
                "tokens" | "review_cycles" | "seconds" => v.as_u64().is_some_and(|n| n > 0),
                _ => false,
            })
    }) {
        return Err("invalid_task_budget".into());
    }
    Ok(())
}

pub fn regression(c: &Value, checks: &[Value], required: bool) -> Result<()> {
    let within = |p: &str| {
        c["tests"]
            .as_array()
            .unwrap()
            .iter()
            .any(|r| Path::new(p).starts_with(r.as_str().unwrap()))
    };
    let Some(v) = c.get("regression") else {
        if required {
            if !cfg!(feature = "legacy-compat") {
                return Err("regression_report_required".into());
            }
            let a = checks.iter().find(|r| r["id"] == "test").unwrap()["argv"]
                .as_array()
                .unwrap();
            let p = a.last().unwrap().as_str().unwrap();
            let command = a[0].as_str().unwrap().rsplit('/').next().unwrap();
            if !(a.len() == 2 || a.len() == 3 && a[1] == "-B")
                || !Regex::new(r"^python(?:3(?:\.\d+)?)?$")
                    .unwrap()
                    .is_match(command)
                || !p.ends_with(".py")
                || !within(p)
            {
                return Err("regression_report_required".into());
            }
            workspace::safe_relative(p)?;
        }
        return Ok(());
    };
    let p = v["path"]
        .as_str()
        .filter(|s| within(s))
        .ok_or("invalid_regression")?;
    let id = v["id"]
        .as_str()
        .filter(|s| !s.trim().is_empty())
        .ok_or("invalid_regression")?;
    if !matches!(v["format"].as_str(), Some("junit" | "pytest" | "jest")) {
        return Err("invalid_regression".into());
    }
    if v.get("targeted")
        .is_some_and(|t| !t.is_boolean() || t == true && (!required || v["format"] != "junit"))
    {
        return Err("invalid_targeted_regression".into());
    }
    if v.get("baseline_skips").is_some_and(|list| {
        v["targeted"] != true || !unique(list, |s| !s.trim().is_empty() && s != id)
    }) {
        return Err("invalid_baseline_skips".into());
    }
    workspace::safe_relative(p)?;
    if v["format"] == "pytest" && id.split("::").next() != Some(p) {
        return Err("regression_path_mismatch".into());
    }
    Ok(())
}
