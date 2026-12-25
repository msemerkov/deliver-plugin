//! GitLab MR pipeline and required-job evidence.
use crate::{
    ci::{required, Api},
    state::{field, sha},
    Result,
};
use serde_json::{json, Value};
use std::collections::BTreeSet;

fn pages(api: &mut Api, path: &str, kind: &str) -> Result<Vec<Value>> {
    let mut seen = BTreeSet::new();
    let mut rows = vec![];
    let sep = if path.contains('?') { '&' } else { '?' };
    for page in 1..=10 {
        let data = api(&[
            "glab",
            "api",
            &format!("{path}{sep}per_page=100&page={page}"),
        ])?;
        let items = data
            .as_array()
            .filter(|v| v.len() <= 100)
            .ok_or_else(|| format!("invalid {kind} response"))?;
        for row in items {
            if !row["id"].as_u64().is_some_and(|v| v > 0 && seen.insert(v)) {
                return Err(format!("invalid or duplicate {kind} id"));
            }
            rows.push(row.clone());
        }
        if items.len() < 100 {
            return Ok(rows);
        }
    }
    Err(format!("incomplete {kind} list"))
}
fn latest(api: &mut Api, path: &str, head: &str) -> Result<Option<(u64, String)>> {
    let mut found = None;
    for r in pages(api, &format!("{path}/pipelines"), "pipeline")? {
        if !sha(&r["sha"], true) || r["status"].as_str().is_none_or(str::is_empty) {
            return Err("invalid pipeline response".into());
        }
        let id = r["id"].as_u64().unwrap();
        if r["sha"] == head && found.as_ref().is_none_or(|(old, _)| id > *old) {
            found = Some((id, field(&r, "status")?.to_owned()))
        }
    }
    Ok(found)
}
fn jobs(api: &mut Api, pipeline: u64, head: &str, required: &BTreeSet<String>) -> Result<Value> {
    let mut missing = required.clone();
    let mut bad = BTreeSet::new();
    let mut failed = false;
    let mut ids = vec![];
    let path = format!("projects/:fullpath/pipelines/{pipeline}/jobs?include_retried=false");
    for j in pages(api, &path, "job")? {
        if j["pipeline"]["id"] != pipeline
            || j["pipeline"]["sha"] != head
            || j["commit"]["id"] != head
            || ["name", "status"]
                .iter()
                .any(|k| j[*k].as_str().is_none_or(str::is_empty))
        {
            return Err("invalid or stale pipeline job".into());
        }
        let name = field(&j, "name")?;
        if required.contains(name) {
            missing.remove(name);
            ids.push(j["id"].as_u64().unwrap());
            if j["status"] != "success" {
                bad.insert(name.to_owned());
                failed |= j["status"] == "failed";
            }
        }
    }
    missing.extend(bad);
    if !missing.is_empty() {
        return Ok(json!({"status":if failed{"failed"}else{"running"},"missing_checks":missing}));
    }
    ids.sort_unstable();
    Ok(json!({"status":"success","job_ids":ids}))
}
pub fn observe(s: &Value, api: &mut Api) -> Result<Value> {
    let path = format!("projects/:fullpath/merge_requests/{}", field(s, "mr_id")?);
    let head = field(s, "pushed_sha")?;
    let required = required(s)?;
    let mut out = json!({"status":"running"});
    let first = latest(api, &path, head)?;
    if let Some((id, status)) = &first {
        if matches!(
            status.as_str(),
            "success" | "failed" | "manual" | "canceled" | "skipped"
        ) {
            out["status"] = json!(status)
        }
        if status == "success" && !required.is_empty() {
            out = jobs(api, *id, head, &required)?;
            if out["status"] == "success" && jobs(api, *id, head, &required)? != out {
                return Err("required jobs changed".into());
            }
        }
        if out["status"] == "success" && latest(api, &path, head)? != first {
            return Err("MR pipeline changed".into());
        }
        out["pipeline_id"] = json!(id)
    }
    let mr = api(&["glab", "api", &path])?;
    if mr["sha"] != head {
        return Err("MR head changed".into());
    }
    if mr["target_branch"] != s["base"] {
        return Err("MR base changed".into());
    }
    if let Some(p) = mr.get("head_pipeline") {
        if out["status"] == "success"
            && (p["id"] != out["pipeline_id"] || p["sha"] != head || p["status"] != "success")
        {
            return Err("MR pipeline changed".into());
        }
    }
    if out["status"] == "failed" {
        out["failure_kind"] = json!("unknown");
        out["failure_evidence"] = json!([])
    }
    Ok(out)
}
