//! Capacity recovery is a ship write. Keep its intent in the private publication
//! record so a lost response or interrupted event cannot authorize another write.
use super::*;
use crate::{ci, github, publish, runner};
use std::{collections::BTreeSet, time::Duration};

const CAPACITY: &str =
    "The job was not acquired by Runner of type hosted even after multiple attempts";
const QUEUE_NOTICE: &str =
    "Due to capacity constraints, jobs targeting macOS arm64 runners may experience longer queue times.";
const INVALID: &str = "unverified_ci_retry";
const MAX_REQUESTS: u64 = 3;
const MAX_POLLS: u64 = 8;

fn number(v: &Value) -> Result<u64> {
    v.as_u64().filter(|n| *n > 0).ok_or(INVALID.into())
}

fn verify_run(s: &Value, run: &Value) -> Result<()> {
    let repo = repository().ok_or(INVALID)?;
    let id = number(&run["databaseId"])?;
    let row = ci::read(&[
        "gh",
        "api",
        &format!("repos/{{owner}}/{{repo}}/actions/runs/{id}"),
    ])?;
    if row["id"] != id
        || row["workflow_id"] != number(&run["workflowDatabaseId"])?
        || row["run_attempt"] != number(&run["attempt"])?
        || row["repository"]["full_name"] != repo
        || row["head_repository"]["full_name"] != repo
        || row["event"] != run["event"]
        || !matches!(row["event"].as_str(), Some("pull_request" | "push"))
        || row["head_branch"] != s["branch"]
        || row["head_sha"] != s["pushed_sha"]
        || row["status"] != "completed"
        || row["status"] != run["status"]
        || row["conclusion"] != run["conclusion"]
    {
        return Err(INVALID.into());
    }
    Ok(())
}

fn unassigned(job: &Value) -> bool {
    let runner = (job.get("runner_name") == Some(&Value::Null) && job["runner_id"].is_null())
        || (job["runner_name"] == "" && job["runner_id"] == 0);
    let group = (job["runner_group_name"].is_null() && job["runner_group_id"].is_null())
        || (job["runner_group_name"] == "" && job["runner_group_id"] == 0);
    runner
        && group
        && job
            .get("steps")
            .is_none_or(|steps| steps.as_array().is_some_and(Vec::is_empty))
}

fn capacity(job: &Value, id: u64, required: &BTreeSet<String>) -> Result<()> {
    if !required.contains(field(job, "name")?) || !unassigned(job) {
        return Err(INVALID.into());
    }
    let annotations = ci::read(&[
        "gh",
        "api",
        &format!("repos/{{owner}}/{{repo}}/check-runs/{id}/annotations"),
    ])?;
    let rows = annotations.as_array().ok_or(INVALID)?;
    let failure = |row: &Value| row["annotation_level"] == "failure" && row["message"] == CAPACITY;
    let notice =
        |row: &Value| row["annotation_level"] == "notice" && row["message"] == QUEUE_NOTICE;
    match rows.as_slice() {
        [one] if failure(one) => Ok(()),
        [a, b] if (failure(a) && notice(b)) || (notice(a) && failure(b)) => Ok(()),
        _ => Err(INVALID.into()),
    }
}

fn jobs(s: &Value, run: &Value, checks: &[Value]) -> Result<Vec<(u64, String)>> {
    let id = number(&run["databaseId"])?;
    let repo = repository().ok_or(INVALID)?;
    let prefix = format!("https://github.com/{repo}/actions/runs/{id}/job/");
    let required = ci::required(s)?;
    let attempt = number(&run["attempt"])?;
    let previous = &s["publication"]["ci_retries"][id.to_string()];
    let mut outstanding = previous["cancelled_jobs"]
        .as_array()
        .cloned()
        .unwrap_or_default();
    let mut current = false;
    let mut ids = BTreeSet::new();
    let mut cancelled = vec![];
    let page = ci::read(&[
        "gh",
        "api",
        &format!("repos/{{owner}}/{{repo}}/actions/runs/{id}/jobs?per_page=100"),
    ])?;
    let rows = page["jobs"].as_array().ok_or(INVALID)?;
    if rows.is_empty()
        || rows.len() > 100
        || page["total_count"] != rows.len()
        || checks
            .iter()
            .filter(|c| {
                c["detailsUrl"]
                    .as_str()
                    .is_some_and(|url| url.starts_with(&prefix))
            })
            .count()
            != rows.len()
    {
        return Err(INVALID.into());
    }
    for job in rows {
        let job_id = number(&job["id"])?;
        let url = format!("{prefix}{job_id}");
        let result = field(job, "conclusion")?;
        // The latest jobs list retains successful peers when only failed jobs rerun.
        let job_attempt = number(&job["run_attempt"])?;
        current |= job_attempt == attempt;
        if !ids.insert(job_id)
            || job["run_id"] != id
            || job_attempt > attempt
            || (job_attempt < attempt && result != "success")
            || previous["cancelled_jobs"]
                .as_array()
                .is_some_and(|jobs| jobs.iter().any(|old| old[0] == job_id))
            || job["head_sha"] != s["pushed_sha"]
            || job["status"] != "completed"
            || field(job, "name")?.is_empty()
            || !checks.iter().any(|c| {
                c["detailsUrl"] == url
                    && c["name"] == job["name"]
                    && c["status"] == "COMPLETED"
                    && c["conclusion"] == result.to_uppercase()
            })
        {
            return Err(INVALID.into());
        }
        if job_attempt > previous["attempt"].as_u64().unwrap_or(0) {
            if let Some(i) = outstanding.iter().position(|old| old[1] == job["name"]) {
                outstanding.swap_remove(i);
            }
        }
        match result {
            "success" => (),
            "cancelled" => {
                capacity(job, job_id, &required)?;
                cancelled.push((job_id, field(job, "name")?.to_owned()));
            }
            _ => return Err(INVALID.into()),
        }
    }
    if !current
        || !outstanding.is_empty()
        || cancelled.is_empty() != (run["conclusion"] == "success")
    {
        return Err(INVALID.into());
    }
    verify_run(s, run)?;
    cancelled.sort_unstable();
    Ok(cancelled)
}

fn request(
    s: &mut Value,
    stamp: &mut String,
    selected: &[Value],
    run: &Value,
    mut record: Value,
) -> Result<()> {
    let id = number(&run["databaseId"])?.to_string();
    let mut retries = s["publication"]["ci_retries"].clone();
    recheck_ci(s)?;
    let mut latest = github::Actions::default();
    ci::observe_actions(s, &mut latest)?;
    if !latest.consistent
        || !latest.selected.contains(run)
        || json!(latest.superseded.get(&number(&run["databaseId"])?)) != record["superseded_run_id"]
        || latest.selected.iter().any(|other| {
            other["status"] == "completed"
                && other["conclusion"] != "success"
                && !selected.contains(other)
        })
        || json!(jobs(s, run, &latest.checks)?) != record["cancelled_jobs"]
    {
        return Err(INVALID.into());
    }
    retries[&id] = record.clone();
    publish::save(s, stamp, json!({"ci_retries":retries}))?;
    github::verify_claim_pr(
        s,
        field(s, "mr_id")?,
        field(s, "pushed_sha")?,
        &mut ci::read,
    )?;
    if publish::remote(field(s, "branch")?)? != s["pushed_sha"] {
        return Err("unexpected_remote_head".into());
    }
    verify_run(s, run)?;
    ci::verify_origin(s)?;
    {
        let _lock = write_lock()?.ok_or(INVALID)?;
        let cmd = runner::remote_command(&["gh", "run", "rerun", &id, "--failed"]);
        if !runner::separate(cmd, Duration::from_secs(90)).is_ok_and(|(out, _)| out.code == Some(0))
        {
            return Err("ci_retry_uncertain".into());
        }
    }
    record["state"] = json!("requested");
    retries[&id] = record;
    publish::save(s, stamp, json!({"ci_retries":retries}))
}

pub fn check_history(
    s: &Value,
    actions: &github::Actions,
    out: &Value,
    retries: &mut Value,
) -> Result<bool> {
    let mut waiting = false;
    if let Some(history) = retries.as_object_mut() {
        for (id, record) in history {
            if record["state"] != "requested" || record["sha"] != s["pushed_sha"] {
                return Err("ci_retry_uncertain".into());
            }
            let run_id = id.parse::<u64>().map_err(|_| INVALID)?;
            let run = actions
                .selected
                .iter()
                .find(|r| r["databaseId"] == run_id)
                .ok_or(INVALID)?;
            let attempt = number(&run["attempt"])?;
            if attempt < number(&record["latest_attempt"])?
                || record["superseded_run_id"] != json!(actions.superseded.get(&run_id))
                || record["workflow"] != run["workflowDatabaseId"]
                || record["event"] != run["event"]
            {
                return Err(INVALID.into());
            }
            record["latest_attempt"] = json!(attempt);
            if run["attempt"] == record["attempt"] {
                if run["status"] == "completed"
                    && !matches!(
                        run["conclusion"].as_str(),
                        Some("success" | "failure" | "cancelled")
                    )
                {
                    return Err(INVALID.into());
                }
                waiting = true;
                if matches!(out["status"].as_str(), Some("failed" | "manual")) {
                    continue;
                }
                let polls = record["polls"].as_u64().ok_or(INVALID)?;
                if polls >= MAX_POLLS {
                    return Err("ci_retry_timeout".into());
                }
                record["polls"] = json!(polls + 1);
            } else if out["status"] == "success" {
                if !actions.consistent || run["conclusion"] != "success" {
                    return Err(INVALID.into());
                }
                jobs(s, run, &actions.checks)?;
            }
        }
    }
    Ok(waiting)
}

pub fn observe(s: &mut Value, stamp: &mut String, ship: bool) -> Result<Value> {
    let mut actions = github::Actions::default();
    let mut out = ci::observe_actions(s, &mut actions)?;
    let mut retries = s["publication"]["ci_retries"].clone();
    let waiting = check_history(s, &actions, &out, &mut retries)?;
    if !retries.is_null() {
        s["publication"]["ci_retries"] = retries.clone();
    }
    if !waiting
        && ship
        && matches!(
            out["status"].as_str(),
            Some("failed" | "canceled" | "running")
        )
        && actions.consistent
        && SESSION.get().is_some_and(|ctx| {
            ctx.grant["permissions"]
                .as_array()
                .is_some_and(|p| p.contains(&json!("retry-ci-capacity")))
        })
    {
        let mut requests = Vec::new();
        for run in &actions.selected {
            if run["status"] != "completed" || run["conclusion"] == "success" {
                continue;
            }
            if !matches!(run["conclusion"].as_str(), Some("failure" | "cancelled")) {
                return Ok(out);
            }
            let count = retries[run["databaseId"].to_string()]["count"]
                .as_u64()
                .unwrap_or(0);
            let Ok(cancelled) = jobs(s, run, &actions.checks) else {
                return Ok(out);
            };
            if count >= MAX_REQUESTS {
                return Ok(out);
            }
            let record = json!({
                "state":"intent", "sha":s["pushed_sha"], "workflow":run["workflowDatabaseId"],
                "superseded_run_id":actions.superseded.get(&number(&run["databaseId"])?),
                "event":run["event"], "attempt":run["attempt"], "cancelled_jobs":cancelled,
                "count":count+1, "polls":0, "latest_attempt":run["attempt"]
            });
            requests.push((run, record));
        }
        if !requests.is_empty() {
            for (run, record) in requests {
                request(s, stamp, &actions.selected, run, record)?;
            }
            out["status"] = json!("running");
        }
    }
    if let Some(history) = s["publication"].get("ci_retries") {
        out["ci_retries"] = history.clone();
    }
    Ok(out)
}
