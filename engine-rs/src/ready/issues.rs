use super::*;
use crate::runner;
use chrono::{DateTime, Utc};
use std::time::Duration;

pub fn stamp(v: &Value) -> Result<DateTime<Utc>> {
    let s = v
        .as_str()
        .filter(|v| v.ends_with('Z'))
        .ok_or("invalid_utc")?;
    DateTime::parse_from_rfc3339(s)
        .map(|t| t.to_utc())
        .map_err(|_| "invalid_timestamp".into())
}

pub(super) fn api(args: &[&str]) -> Result<Value> {
    let cmd =
        runner::remote_command(&[&["gh", "api", "--hostname", "github.com"][..], args].concat());
    let (out, _) =
        runner::separate(cmd, Duration::from_secs(90)).map_err(|_| "github_unavailable")?;
    if out.code != Some(0) {
        return Err("github_unavailable".into());
    }
    profile::strict(std::str::from_utf8(&out.data).map_err(|_| "invalid_response")?)
        .ok_or("invalid_response".into())
}
fn pages(endpoint: &str) -> Result<Vec<Value>> {
    let response = api(&[endpoint, "--paginate", "--slurp"])?;
    let rows = response.as_array().ok_or("invalid_page")?;
    if rows.iter().all(Value::is_object) {
        return Ok(rows.clone());
    }
    let mut all = vec![];
    for page in rows {
        all.extend_from_slice(page.as_array().ok_or("invalid_page")?)
    }
    Ok(all)
}

pub fn label(repo: &str, number: u64) -> Result<()> {
    let rows = api(&[
        &format!("repos/{repo}/issues/{number}/labels"),
        "-X",
        "POST",
        "-F",
        "labels[]=needs-human",
    ])?;
    if rows
        .as_array()
        .is_some_and(|a| a.iter().any(|v| v["name"] == "needs-human"))
    {
        Ok(())
    } else {
        Err("label_unconfirmed".into())
    }
}

pub fn list(repo: &str) -> Result<Vec<u64>> {
    let mut ordered = vec![];
    let mut seen = std::collections::BTreeSet::new();
    for issue in pages(&format!(
        "repos/{repo}/issues?state=open&labels=agent-ready&per_page=100&sort=created&direction=asc"
    ))? {
        if issue.get("pull_request").is_some() {
            continue;
        }
        let n = issue["number"]
            .as_u64()
            .filter(|n| *n > 0)
            .ok_or("invalid_number")?;
        if !seen.insert(n) {
            return Err("ambiguous_issue_order".into());
        }
        ordered.push((stamp(&issue["created_at"])?, n));
    }
    ordered.sort();
    Ok(ordered.into_iter().map(|(_, n)| n).collect())
}

fn criteria(body: &str) -> bool {
    let mut comment = false;
    let mut found = false;
    let mut fence: Option<(char, usize)> = None;
    for raw in body.lines() {
        let line = raw.trim_start_matches(' ');
        if raw.len() - line.len() > 3 || line.starts_with('\t') {
            continue;
        }
        let line = line.trim_end();
        if let Some((marker, width)) = fence {
            if line.len() >= width && line.chars().all(|c| c == marker) {
                fence = None
            }
            continue;
        }
        if !comment && (line.starts_with("~~~") || line.starts_with("```")) {
            let marker = line.chars().next().unwrap();
            fence = Some((marker, line.len() - line.trim_start_matches(marker).len()));
            continue;
        }
        if line.contains("<!--") {
            comment = true
        }
        if comment {
            if line.contains("-->") {
                comment = false
            }
            continue;
        }
        if line.starts_with('#') {
            let title = line.trim_start_matches('#');
            found = line.len() - title.len() <= 6
                && title.starts_with([' ', '\t'])
                && matches!(
                    title
                        .trim()
                        .trim_end_matches(['#', ':', ' '])
                        .to_lowercase()
                        .as_str(),
                    "acceptance criteria" | "критерии приёмки"
                );
        } else if found && line.chars().any(char::is_alphanumeric) {
            return true;
        }
    }
    false
}

fn edited(repo: &str, number: u64) -> Result<Option<DateTime<Utc>>> {
    let (owner, name) = repo.split_once('/').ok_or("invalid_repo")?;
    let data=api(&["graphql","-f","query=query($owner:String!,$repo:String!,$n:Int!){repository(owner:$owner,name:$repo){issue(number:$n){lastEditedAt}}}",
 "-f",&format!("owner={owner}"),"-f",&format!("repo={name}"),"-F",&format!("n={number}")])?;
    if data.get("errors").is_some() {
        return Err("unknown_edit_history".into());
    }
    match data["data"]["repository"]["issue"].get("lastEditedAt") {
        Some(Value::Null) => Ok(None),
        Some(v) => stamp(v).map(Some),
        None => Err("unknown_edit_history".into()),
    }
}

pub fn eligible(p: &Value, n: u64) -> Result<Value> {
    ticket(p, n, None)
}

pub fn before_label(repo: &str, n: u64) -> Result<String> {
    let issue = api(&[&format!("repos/{repo}/issues/{n}")])?;
    if issue["labels"]
        .as_array()
        .ok_or("missing_labels")?
        .iter()
        .any(|r| r["name"] == "needs-human")
    {
        return Err("preexisting_label".into());
    }
    Ok(field(&api(&["user"])?, "login")?.to_owned())
}

fn last_label(events: &[Value]) -> Option<&Value> {
    events.iter().rev().find(|e| {
        matches!(e["event"].as_str(), Some("labeled" | "unlabeled"))
            && e["label"]["name"] == "needs-human"
    })
}

pub fn label_event(repo: &str, n: u64, owner: &str) -> Result<u64> {
    let events = pages(&format!("repos/{repo}/issues/{n}/events?per_page=100"))?;
    last_label(&events)
        .filter(|e| e["event"] == "labeled" && e["actor"]["login"] == owner)
        .and_then(|e| e["id"].as_u64())
        .ok_or("unconfirmed_label_owner".into())
}

pub fn remove_label(repo: &str, n: u64) -> Result<()> {
    let labels = api(&[
        &format!("repos/{repo}/issues/{n}/labels/needs-human"),
        "-X",
        "DELETE",
    ])?;
    if labels
        .as_array()
        .is_some_and(|rows| rows.iter().all(|r| r["name"] != "needs-human"))
    {
        Ok(())
    } else {
        Err("label_unconfirmed".into())
    }
}

pub fn ticket(p: &Value, n: u64, owned: Option<u64>) -> Result<Value> {
    let repo = field(p, "repository")?;
    let endpoint = format!("repos/{repo}/issues/{n}");
    let issue = api(&[&endpoint])?;
    let url = format!("https://github.com/{repo}/issues/{n}");
    if issue["number"] != n
        || issue["html_url"] != url
        || issue["state"] != "open"
        || issue.get("pull_request").is_some()
        || field(&issue, "title")?.trim().is_empty()
        || !criteria(field(&issue, "body")?)
    {
        return Err("ineligible_issue".into());
    }
    let mut human = false;
    let mut template = None;
    let mut ready = false;
    for row in issue["labels"].as_array().ok_or("missing_labels")? {
        let label = field(row, "name")?;
        if label.eq_ignore_ascii_case("needs-human") {
            if owned.is_none() {
                return Err("needs-human".into());
            }
            human = true;
        }
        ready |= label == "agent-ready";
        if let Some(name) = label.strip_prefix("deliver-template:") {
            if template.replace(name).is_some() || p["templates"].get(name).is_none() {
                return Err("invalid_template".into());
            }
        }
    }
    let name = template
        .filter(|_| ready)
        .ok_or("missing_ready_or_template")?;
    let mut changed = stamp(&issue["created_at"])?;
    let mut latest = None;
    let mut last_ready = None;
    let mut template_set = false;
    let mut prior = None;
    let events = pages(&format!("{endpoint}/events?per_page=100"))?;
    if let Some(id) = owned {
        if !human || !last_label(&events).is_some_and(|e| e["id"] == id && e["event"] == "labeled")
        {
            return Err("label_changed".into());
        }
    }
    for row in &events {
        let event = field(row, "event")?;
        let at = stamp(&row["created_at"])?;
        let id = row["id"].as_u64().ok_or("invalid_event")?;
        if prior.is_some_and(|key| key >= (at, id)) {
            return Err("ambiguous_history".into());
        }
        prior = Some((at, id));
        if matches!(event, "renamed" | "edited") {
            changed = changed.max(at)
        }
        if !matches!(event, "labeled" | "unlabeled") {
            continue;
        }
        let label = field(&row["label"], "name")?;
        if let Some(t) = label.strip_prefix("deliver-template:") {
            changed = changed.max(at);
            if t == name {
                template_set = event == "labeled"
            }
        }
        if label == "agent-ready" {
            if last_ready == Some(at) {
                return Err("ambiguous_ready_order".into());
            }
            last_ready = Some(at);
            latest = Some((event, at, id, field(&row["actor"], "login")?.to_owned()));
        }
    }
    let ("labeled", at, id, actor) = latest.ok_or("missing_ready_history")? else {
        return Err("ready_removed".into());
    };
    if stamp(&issue["updated_at"])? < at
        || !template_set
        || at <= changed
        || edited(repo, n)?.is_some_and(|t| t >= at)
        || !p["trusted_labelers"]
            .as_array()
            .unwrap()
            .iter()
            .any(|v| v == &actor)
    {
        return Err("stale_or_untrusted_ready".into());
    }
    if api(&[&endpoint])? != issue {
        return Err("issue_changed".into());
    }
    let mut ticket = crate::view::select(&issue, "number title body");
    ticket["template"] = json!(name);
    ticket["url"] = json!(url);
    ticket["ready_at"] = json!(at.to_rfc3339_opts(chrono::SecondsFormat::AutoSi, true));
    ticket["digest"] = json!(digest(&json!([
        ticket,
        id,
        actor,
        issue["id"],
        issue["created_at"]
    ])));
    Ok(ticket)
}
