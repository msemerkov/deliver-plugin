//! Validate the optional requirement mapping and bind it to this GREEN report.
use crate::{profile::printable, regression, reports, workspace, Result};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};

fn label(v: &Value, max: usize) -> bool {
    v.as_str()
        .is_some_and(|s| !s.is_empty() && s.trim() == s && s.chars().count() <= max && printable(s))
}
pub fn load(s: &Value) -> Result<Option<Value>> {
    let path = workspace::safe_relative(".agents/deliver/matrix.json")?;
    if !path.try_exists().map_err(|_| "invalid_matrix")? {
        return Ok(None);
    }
    let mut doc: Value =
        serde_json::from_slice(&workspace::read_regular(&path).map_err(|_| "invalid_matrix")?)
            .map_err(|_| "invalid_matrix")?;
    let base = reports::matrix(s, true)?;
    if !doc
        .as_object()
        .is_some_and(|o| o.keys().eq(base.as_object().unwrap().keys()))
    {
        return Err("invalid_matrix".into());
    }
    if ["flow_id", "spec_hash", "contract_hash"]
        .iter()
        .any(|k| doc[*k] != base[*k] || doc[*k] != s[*k])
    {
        return Err("stale_matrix".into());
    }
    if !matches!(
        doc["format"].as_str(),
        Some("pytest" | "jest" | "junit" | "script" | "none")
    ) || (base["format"] != "none" || doc["format"] == "script")
        && doc["format"] != base["format"]
    {
        return Err("invalid_matrix_format".into());
    }
    let mut seen = BTreeSet::new();
    let rows = doc["requirements"].as_array_mut().ok_or("invalid_matrix")?;
    for row in rows.iter() {
        let mut tests = BTreeSet::new();
        if !row.as_object().is_some_and(|o| {
            o.keys()
                .all(|k| matches!(k.as_str(), "id" | "tests" | "gap"))
        }) || !label(&row["id"], 128)
            || !seen.insert(row["id"].as_str().unwrap().to_string())
            || !row["tests"].as_array().is_some_and(|a| {
                a.iter()
                    .all(|v| label(v, 512) && tests.insert(v.as_str().unwrap()))
            })
            || row.get("gap").is_some_and(|g| !label(g, 512))
        {
            return Err("invalid_matrix_requirement".into());
        }
    }
    rows.extend(
        base["requirements"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|v| !seen.contains(v["id"].as_str().unwrap()))
            .cloned(),
    );
    if rows.is_empty() {
        return Err("matrix_requirements_missing".into());
    }
    Ok(Some(doc))
}
fn outcomes(
    fmt: &str,
    data: &[u8],
    check: &Value,
    tests: &Value,
) -> Option<BTreeMap<String, String>> {
    let mut map = BTreeMap::new();
    if fmt == "script" {
        map.insert(check["test_id"].as_str()?.into(), "passed".into());
        return Some(map);
    }
    if tests.as_object()?.is_empty() {
        return None;
    }
    let cwd = std::env::current_dir().ok()?;
    for case in regression::parse(fmt, data)?.cases {
        if !label(&json!(case.name), 512) {
            return None;
        }
        let missing = case.source.as_ref().is_some_and(|p| {
            !p.is_empty()
                && !cwd.join(p).canonicalize().ok().is_some_and(|path| {
                    path.strip_prefix(&cwd)
                        .ok()
                        .and_then(|r| r.to_str())
                        .is_some_and(|s| tests.get(s).is_some())
                })
        });
        let status = if missing {
            "missing"
        } else {
            match case.status.as_str() {
                "pending" | "disabled" | "todo" | "xfailed" => "skipped",
                s @ ("passed" | "failed" | "skipped" | "missing") => s,
                _ => "unverified",
            }
        };
        map.entry(case.name)
            .and_modify(|v| *v = "ambiguous".into())
            .or_insert_with(|| status.into());
    }
    Some(map)
}
pub fn evaluate(doc: &Value, data: &[u8], check: &Value, tests: &Value) -> Value {
    let results = outcomes(doc["format"].as_str().unwrap(), data, check, tests);
    let mut rows = vec![];
    for item in doc["requirements"].as_array().unwrap() {
        let mut cases = vec![];
        let mut gaps = vec![];
        for name in item["tests"].as_array().unwrap() {
            let status = results.as_ref().map_or("unverified", |m| {
                m.get(name.as_str().unwrap())
                    .map_or("missing", String::as_str)
            });
            if status != "passed" && !gaps.contains(&status) {
                gaps.push(status)
            }
            cases.push(json!({"id":name,"status":status}));
        }
        let covered = !cases.is_empty() && gaps.is_empty() && item.get("gap").is_none();
        let mut row =
            json!({"id":item["id"],"tests":cases,"status":if covered{"covered"}else{"uncovered"}});
        if !covered {
            row["gap"] = item.get("gap").cloned().unwrap_or_else(|| {
                if gaps.is_empty() {
                    json!("no_tests")
                } else {
                    json!(gaps.join(", "))
                }
            })
        }
        rows.push(row);
    }
    json!({"format":doc["format"],"requirements":rows,"report_sha256":check["report_sha256"]})
}
