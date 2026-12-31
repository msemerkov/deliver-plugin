//! GitHub rollup, Actions concurrency and branch protection evidence.
use crate::{
    budget,
    canonical::digest,
    ci::{required, Api},
    state::field,
    Result,
};
use regex::Regex;
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    sync::LazyLock,
    time::SystemTime,
};

pub const QUERY: &str = r#"query=query($owner:String!, $repo:String!, $number:Int!) {
  repository(owner:$owner, name:$repo) {
    pullRequest(number:$number) {
      headRefOid baseRefName
      baseRef { branchProtectionRule {
        requiresStatusChecks requiredStatusChecks { context app { databaseId } }
      } }
    }
  }
}"#;
fn name(c: &Value) -> &str {
    c["name"]
        .as_str()
        .filter(|v| !v.is_empty())
        .or_else(|| c["context"].as_str())
        .unwrap_or("")
}
fn outcome(c: &Value) -> &str {
    c["conclusion"]
        .as_str()
        .filter(|v| !v.is_empty())
        .or_else(|| c["state"].as_str())
        .unwrap_or("")
}
fn status(c: &Value) -> &'static str {
    let state = c["state"].as_str().filter(|v| !v.is_empty()).or_else(|| {
        if c["status"] == "COMPLETED" {
            c["conclusion"].as_str()
        } else {
            None
        }
    });
    match state {
        Some("SUCCESS") => "success",
        Some("FAILURE" | "ERROR" | "STARTUP_FAILURE" | "TIMED_OUT") => "failed",
        Some("CANCELLED") => "canceled",
        Some("ACTION_REQUIRED") => "manual",
        Some("SKIPPED" | "NEUTRAL") => "skipped",
        _ => "running",
    }
}
pub fn encode(base: &str) -> String {
    let mut value = String::new();
    for b in base.bytes() {
        if b.is_ascii_alphanumeric() || b"-._~".contains(&b) {
            value.push(b as char)
        } else {
            value.push_str(&format!("%{b:02X}"))
        }
    }
    value
}
fn enforce(s: &Value, api: &mut Api, checks: &[&Value], out: &mut Value) -> Result<()> {
    let mut required = required(s)?;
    let mut pinned = BTreeSet::new();
    let data = api(&[
        "gh",
        "api",
        "graphql",
        "-f",
        QUERY,
        "-F",
        "owner={owner}",
        "-F",
        "repo={repo}",
        "-F",
        &format!("number={}", field(s, "mr_id")?),
    ])?;
    let pr = &data["data"]["repository"]["pullRequest"];
    if pr["headRefOid"] != s["pushed_sha"] || pr["baseRefName"] != s["base"] {
        return Err("PR head or base changed".into());
    }
    let invalid = "invalid GitHub branch rules";
    let rule = pr["baseRef"].get("branchProtectionRule").ok_or(invalid)?;
    if !rule.is_null() && rule["requiresStatusChecks"].as_bool().ok_or(invalid)? {
        for item in rule["requiredStatusChecks"].as_array().ok_or(invalid)? {
            let context = field(item, "context")?.to_owned();
            required.insert(context.clone());
            if let Some(app) = item.get("app").ok_or(invalid)?.as_object() {
                pinned.insert((
                    context,
                    app.get("databaseId")
                        .and_then(Value::as_u64)
                        .ok_or(invalid)?,
                ));
            } else if !item["app"].is_null() {
                return Err(invalid.into());
            }
        }
    }
    let rules = api(&[
        "gh",
        "api",
        &format!(
            "repos/{{owner}}/{{repo}}/rules/branches/{}?per_page=100",
            encode(field(s, "base")?)
        ),
    ])?;
    for r in rules
        .as_array()
        .filter(|a| a.len() < 100)
        .ok_or("incomplete GitHub branch rules")?
    {
        match field(r, "type")? {
            "workflows" => return Err("required workflow rules need separate verification".into()),
            "required_status_checks" => {
                for item in r["parameters"]["required_status_checks"]
                    .as_array()
                    .ok_or(invalid)?
                {
                    let context = field(item, "context")?.to_owned();
                    required.insert(context.clone());
                    let id = &item["integration_id"];
                    if !id.is_null() && id != -1 {
                        pinned.insert((context, id.as_u64().ok_or(invalid)?));
                    }
                }
            }
            _ => (),
        }
    }
    let mut missing = required.clone();
    for c in checks {
        if c["state"] == "SUCCESS" || c["status"] == "COMPLETED" && c["conclusion"] == "SUCCESS" {
            missing.remove(name(c));
        }
    }
    if !pinned.is_empty() {
        let runs = api(&[
            "gh",
            "api",
            &format!(
                "repos/{{owner}}/{{repo}}/commits/{}/check-runs?per_page=100",
                field(s, "pushed_sha")?
            ),
        ])?;
        for row in runs["check_runs"].as_array().ok_or("invalid check runs")? {
            if row["head_sha"] == s["pushed_sha"] && row["conclusion"] == "success" {
                pinned.remove(&(
                    field(row, "name")?.into(),
                    row["app"]["id"].as_u64().ok_or("invalid check runs")?,
                ));
            }
        }
        missing.extend(pinned.into_iter().map(|(n, _)| n));
    }
    // Only the selected checks reach enforce. A successful StatusContext
    // cannot satisfy a skipped required CheckRun with the same name.
    let mut skipped = false;
    if s.get("claim").is_some() {
        for check in checks {
            let key = name(check);
            if required.contains(key) && status(check) == "skipped" {
                missing.insert(key.to_owned());
                skipped |= !checks
                    .iter()
                    .any(|c| name(c) == key && status(c) == "running");
            }
        }
    }
    if !missing.is_empty() {
        out["status"] = json!(if skipped { "skipped" } else { "running" });
        out["missing_checks"] = json!(missing);
    } else if required.is_empty() {
        if let Some(last) = s["journal"].as_array().and_then(|a| a.last()) {
            let mut rows: Vec<_> = checks
                .iter()
                .map(|c| {
                    let mut row = vec![name(c), c["detailsUrl"].as_str().unwrap_or(""), outcome(c)];
                    // StatusContext identifies a replacement via targetUrl and
                    // createdAt, even when the context and result stay the same.
                    if c.get("context").is_some()
                        && (c.get("targetUrl").is_some() || c.get("createdAt").is_some())
                    {
                        row.push(c["targetUrl"].as_str().unwrap_or(""));
                        row.push(c["createdAt"].as_str().unwrap_or(""));
                    } else if c.get("name").is_some()
                        && ["workflowName", "startedAt", "completedAt"]
                            .iter()
                            .any(|k| c.get(k).is_some())
                    {
                        // External CheckRuns can reuse the same details URL.
                        // A new execution starts a fresh quiet period.
                        for field in ["workflowName", "startedAt", "completedAt"] {
                            row.push(c[field].as_str().unwrap_or(""));
                        }
                    }
                    row
                })
                .collect();
            rows.sort();
            let candidate = digest(&json!([s["pushed_sha"], rows]));
            let prev = &last["evidence"];
            let now = chrono::DateTime::<chrono::Utc>::from(SystemTime::now());
            let since = if prev["candidate"] == candidate {
                let d = chrono::DateTime::parse_from_rfc3339(field(prev, "candidate_since")?)
                    .map_err(|_| "invalid_candidate_since")?
                    .to_utc();
                if now.signed_duration_since(d) >= chrono::Duration::seconds(15) {
                    return Ok(());
                }
                d
            } else {
                now
            };
            out["status"] = json!("running");
            out["candidate"] = json!(candidate);
            out["candidate_since"] = json!(budget::iso(since));
        }
    }
    Ok(())
}

type Key<'a> = (Option<&'a str>, Option<&'a str>, Option<&'a str>);
fn key(c: &Value, active: bool) -> Key<'_> {
    let (wf, url) = if active {
        ("workflow", "link")
    } else {
        ("workflowName", "detailsUrl")
    };
    (c[wf].as_str(), c["name"].as_str(), c[url].as_str())
}
fn cancelled(api: &mut Api, jobs: &[&Value]) -> Result<bool> {
    static ID: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"/job/(\d+)$").unwrap());
    static MESSAGE: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"^Canceling since a higher priority waiting request for .+ exists$").unwrap()
    });
    let ids: BTreeSet<u64> = jobs
        .iter()
        .filter(|j| j["conclusion"] == "CANCELLED")
        .filter_map(|j| ID.captures(j["detailsUrl"].as_str()?)?[1].parse().ok())
        .collect();
    for id in ids.into_iter().take(5) {
        let rows = api(&[
            "gh",
            "api",
            &format!("repos/{{owner}}/{{repo}}/check-runs/{id}/annotations"),
        ])?;
        if rows
            .as_array()
            .ok_or("invalid annotations")?
            .iter()
            .any(|r| {
                r["message"]
                    .as_str()
                    .is_some_and(|m| MESSAGE.is_match(m.trim()))
            })
        {
            return Ok(true);
        }
    }
    Ok(false)
}
fn number(v: &Value) -> Result<u64> {
    v.as_u64()
        .or_else(|| v.as_str()?.parse().ok())
        .ok_or("invalid Actions run".into())
}
type Jobs<'a> = BTreeMap<u64, Vec<&'a Value>>;
fn select<'a>(
    api: &mut Api,
    group: &[&'a Value],
    visible: &Jobs,
    active: &BTreeSet<Key>,
    retries: &Value,
    superseded: &mut BTreeMap<u64, u64>,
) -> Result<&'a Value> {
    let mut sorted = Vec::new();
    for r in group.iter() {
        sorted.push(((number(&r["number"])?, number(&r["attempt"])?), *r));
    }
    sorted.sort_by_key(|(k, _)| std::cmp::Reverse(*k));
    let last = sorted[0].1;
    if sorted.len() > 1
        && last["status"] == "completed"
        && last["conclusion"] == "cancelled"
        && last["createdAt"].as_str().is_some_and(|v| !v.is_empty())
        && last["attempt"] == 1
    {
        let prior = sorted[1].1;
        let id = number(&last["databaseId"])?;
        let winner_id = number(&prior["databaseId"])?;
        let retry = &retries[winner_id.to_string()];
        if let (Some(loser), Some(winner)) = (visible.get(&id), visible.get(&winner_id)) {
            if prior["createdAt"] == last["createdAt"]
                && prior["number"] != last["number"]
                && (prior["attempt"] == 1
                    || (number(&prior["attempt"])? > 1
                        && retry["state"] == "requested"
                        && retry["superseded_run_id"] == id))
                && loser
                    .iter()
                    .all(|l| l["name"].is_string() && winner.iter().any(|w| w["name"] == l["name"]))
                && winner.iter().all(|c| active.contains(&key(c, false)))
                && !loser.iter().any(|c| active.contains(&key(c, false)))
                && cancelled(api, loser)?
            {
                superseded.insert(winner_id, id);
                return Ok(prior);
            }
        }
    }
    Ok(last)
}
fn classify(s: &Value, failures: Vec<Value>, out: &mut Value) {
    let mut kinds = BTreeSet::new();
    let mut evidence = vec![];
    for c in failures {
        let check = name(&c);
        let conclusion = outcome(&c);
        let kind = if conclusion == "STARTUP_FAILURE" {
            "infrastructure"
        } else {
            s["config"]["failure_checks"][check]
                .as_str()
                .unwrap_or("unknown")
        };
        kinds.insert(kind);
        evidence.push(json!({"check":if check.is_empty(){Value::Null}else{json!(check)},"conclusion":conclusion,"kind":kind}));
    }
    out["failure_evidence"] = json!(evidence);
    out["failure_kind"] = json!(if kinds.len() == 1 {
        *kinds.first().unwrap()
    } else {
        "unknown"
    });
}

#[derive(Default)]
pub struct Actions {
    pub selected: Vec<Value>,
    pub checks: Vec<Value>,
    pub consistent: bool,
    pub superseded: BTreeMap<u64, u64>,
}

fn observation(s: &Value, api: &mut Api, checks: &[Value], actions: &mut Actions) -> Result<Value> {
    static RUN: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"/actions/runs/(\d+)(?:/|$)").unwrap());
    let mut visible = Jobs::new();
    let mut order = vec![];
    let mut current = vec![];
    for c in checks {
        if !c.is_object() {
            return Err("invalid checks response".into());
        }
        if let Some(m) = RUN
            .captures(c["detailsUrl"].as_str().unwrap_or(""))
            .filter(|_| c["workflowName"].as_str().is_some_and(|v| !v.is_empty()))
        {
            let id = m[1].parse().map_err(|_| "invalid Actions run")?;
            if !visible.contains_key(&id) {
                order.push(id)
            }
            visible.entry(id).or_default().push(c)
        } else {
            current.push(c)
        }
    }
    let claimed = s.get("claim").is_some();
    let mut groups: Vec<((u64, &str), Vec<&Value>)> = vec![];
    let mut seen = BTreeSet::new();
    let mut numbers = BTreeSet::new();
    let runs;
    if !visible.is_empty() || claimed && s["publication"].get("ci_retries").is_some() {
        let fields = concat!(
            "databaseId,workflowDatabaseId,number,attempt,headSha,headBranch,",
            "event,status,conclusion,createdAt,updatedAt"
        );
        let mut args = vec![
            "gh",
            "run",
            "list",
            "--commit",
            field(s, "pushed_sha")?,
            "--branch",
            field(s, "branch")?,
        ];
        if !claimed {
            args.extend(["--event", "pull_request"]);
        }
        args.extend(["--limit", "100", "--json", fields]);
        runs = api(&args)?;
        for run in runs
            .as_array()
            .filter(|a| a.len() < 100)
            .ok_or("incomplete Actions run list")?
        {
            if field(run, "headSha")? != s["pushed_sha"]
                || field(run, "headBranch")? != s["branch"]
                || !(field(run, "event")? == "pull_request" || claimed && run["event"] == "push")
            {
                continue;
            }
            let workflow = (number(&run["workflowDatabaseId"])?, field(run, "event")?);
            let id = number(&run["databaseId"])?;
            if claimed && (!seen.insert(id) || !numbers.insert((workflow, number(&run["number"])?)))
            {
                return Err("duplicate Actions run".into());
            }
            order.retain(|n| *n != id);
            if let Some((_, g)) = groups.iter_mut().find(|(k, _)| *k == workflow) {
                g.push(run)
            } else {
                groups.push((workflow, vec![run]))
            }
        }
    }
    actions.consistent = order.is_empty()
        && current
            .iter()
            .all(|c| matches!(status(c), "success" | "running" | "skipped"));
    for id in order {
        current.extend(&visible[&id]);
    }
    let named = visible
        .values()
        .flatten()
        .any(|c| c["name"].as_str().is_some_and(|v| !v.is_empty()));
    let active = if named {
        api(&[
            "gh",
            "pr",
            "checks",
            field(s, "mr_id")?,
            "--json",
            "name,state,link,workflow",
        ])?
    } else {
        json!([])
    };
    let active = active.as_array().ok_or("invalid current PR checks")?;
    let keys = active.iter().map(|c| key(c, true)).collect();
    let mut times: Vec<_> = current
        .iter()
        .map(|c| {
            c["completedAt"]
                .as_str()
                .filter(|v| !v.is_empty())
                .or_else(|| c["createdAt"].as_str())
        })
        .collect();
    let mut results: BTreeSet<_> = current.iter().map(|c| status(c)).collect();
    let mut failures: Vec<Value> = current
        .iter()
        .filter(|c| status(c) == "failed")
        .map(|c| (*c).clone())
        .collect();
    let mut ids = vec![];
    let retries = if claimed {
        &s["publication"]["ci_retries"]
    } else {
        &Value::Null
    };
    for (_, group) in groups {
        let run = select(
            api,
            &group,
            &visible,
            &keys,
            retries,
            &mut actions.superseded,
        )?;
        let id = number(&run["databaseId"])?;
        if claimed {
            actions.selected.push(run.clone());
        }
        let Some(details) = visible.get(&id) else {
            actions.consistent &= run["status"] != "completed";
            results.insert("running");
            continue;
        };
        if claimed && (run["status"] != "completed" || run["conclusion"] == "success") {
            actions.consistent &= details
                .iter()
                .all(|c| matches!(status(c), "success" | "running" | "skipped"));
        }
        ids.push(id);
        current.extend(details);
        let summary = json!({"status":field(run,"status")?.to_uppercase(),"conclusion":run["conclusion"].as_str().unwrap_or("").to_uppercase()});
        let retry = &retries[id.to_string()];
        // A capacity cancellation can leave a failed run summary without
        // failed jobs. Ignore only that stale attempt, never another run.
        let result = if retry["state"] == "requested" && retry["attempt"] == run["attempt"] {
            if details.iter().any(|c| status(c) == "failed") {
                "failed"
            } else if details.iter().any(|c| status(c) == "manual") {
                "manual"
            } else {
                "running"
            }
        } else {
            status(&summary)
        };
        results.insert(result);
        if result == "failed" {
            let n = failures.len();
            failures.extend(
                details
                    .iter()
                    .filter(|c| status(c) == "failed")
                    .map(|c| (*c).clone()),
            );
            if failures.len() == n {
                failures.push(summary)
            }
        }
        times.push(run["updatedAt"].as_str());
    }
    if named {
        for c in active {
            let result = status(c);
            results.insert(result);
            if result == "failed" {
                failures.push(c.clone())
            }
        }
        if claimed || results.iter().all(|r| matches!(*r, "success" | "skipped")) {
            let selected: BTreeSet<_> = current
                .iter()
                .filter(|c| c["workflowName"].as_str().is_some_and(|v| !v.is_empty()))
                .map(|c| (key(c, false), status(c)))
                .collect();
            let live = active
                .iter()
                .filter(|c| c["workflow"].as_str().is_some_and(|v| !v.is_empty()))
                .map(|c| (key(c, true), status(c)))
                .collect();
            if selected.is_empty() || selected != live {
                actions.consistent = false;
                if results.iter().all(|r| matches!(*r, "success" | "skipped")) {
                    results.insert("running");
                }
            }
        }
    }
    if claimed {
        actions.checks = current.iter().map(|c| (*c).clone()).collect();
        actions.consistent &= named
            && active.iter().all(|c| {
                matches!(status(c), "success" | "running" | "skipped")
                    || status(c) == "canceled"
                        && c["workflow"].as_str().is_some_and(|wf| !wf.is_empty())
            });
    }
    let result = [
        "failed", "manual", "running", "canceled", "success", "skipped",
    ]
    .into_iter()
    .find(|k| results.contains(k))
    .unwrap_or("running");
    let mut out = json!({"status":result});
    if !ids.is_empty() {
        ids.sort_unstable();
        out["run_ids"] = json!(ids)
    }
    if !actions.superseded.is_empty() {
        let mut superseded: Vec<_> = actions.superseded.values().copied().collect();
        superseded.sort_unstable();
        out["superseded_run_ids"] = json!(superseded)
    }
    if result == "failed" {
        classify(s, failures, &mut out)
    }
    if result == "success" {
        enforce(s, api, &current, &mut out)?
    }
    if out["status"] == "success"
        && !times.is_empty()
        && times.iter().all(|v| v.is_some_and(|t| !t.is_empty()))
    {
        out["completed_at"] = json!(times.into_iter().flatten().max())
    }
    Ok(out)
}

const CLAIM_FIELDS: &str = "headRefOid,headRefName,baseRefName,isCrossRepository,state,labels,url";

fn claim_binding(s: &Value, id: &str, head: &str, pr: &Value) -> Result<()> {
    let repo = crate::ready::repository().ok_or("claim_context_required")?;
    if pr["headRefOid"] != head {
        return Err("PR head changed".into());
    }
    if pr["state"] != "OPEN"
        || pr["labels"] != json!([])
        || pr["isCrossRepository"] != false
        || pr["headRefName"] != s["branch"]
        || pr["baseRefName"] != s["base"]
        || pr["url"] != format!("https://github.com/{repo}/pull/{id}")
    {
        return Err("pr_binding_changed".into());
    }
    Ok(())
}

pub fn verify_claim_pr(s: &Value, id: &str, head: &str, api: &mut Api) -> Result<()> {
    let pr = api(&["gh", "pr", "view", id, "--json", CLAIM_FIELDS])?;
    claim_binding(s, id, head, &pr)
}

pub fn observe(s: &Value, api: &mut Api, actions: &mut Actions) -> Result<Value> {
    let id = field(s, "mr_id")?;
    let claimed = s.get("claim").is_some();
    let fields = if claimed {
        format!("{CLAIM_FIELDS},statusCheckRollup")
    } else {
        "headRefOid,statusCheckRollup,state,mergedAt".into()
    };
    let pr = api(&["gh", "pr", "view", id, "--json", &fields])?;
    if claimed {
        claim_binding(s, id, field(s, "pushed_sha")?, &pr)?;
    } else if pr["headRefOid"] != s["pushed_sha"] {
        return Err("PR head changed".into());
    }
    let mut out = observation(
        s,
        api,
        pr["statusCheckRollup"]
            .as_array()
            .ok_or("invalid checks response")?,
        actions,
    )?;
    if let Some(state) = pr["state"].as_str().filter(|s| !s.is_empty()) {
        out["pr_status"] = json!(state.to_lowercase());
        if state == "MERGED" {
            out["merged_at"] = pr["mergedAt"].clone()
        }
    }
    if out["status"] == "success" {
        if claimed {
            verify_claim_pr(s, id, field(s, "pushed_sha")?, api)?;
            if crate::publish::remote(field(s, "branch")?)? != s["pushed_sha"] {
                return Err("unexpected_remote_head".into());
            }
        } else if out.get("run_ids").is_some()
            && api(&["gh", "pr", "view", id, "--json", "headRefOid"])?["headRefOid"]
                != s["pushed_sha"]
        {
            return Err("PR head changed".into());
        }
    }
    Ok(out)
}
