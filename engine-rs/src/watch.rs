//! Standalone observation only. A terminal result never authorizes a transition.
use crate::{doctor, runner};
use serde_json::Value;
use std::{os::unix::process::CommandExt, thread, time::Duration};

fn latest(bytes: &[u8], sha: &str) -> Option<(String, bool)> {
    let rows: Vec<Value> = serde_json::from_slice(bytes).ok()?;
    let mut best = None;
    for row in rows {
        if row["sha"] != sha {
            continue;
        }
        let id = row["id"].as_u64()?;
        if best.as_ref().is_none_or(|(old, _)| id >= *old) {
            best = Some((id, row));
        }
    }
    let Some((id, row)) = best else {
        return Some((String::new(), false));
    };
    let status = row["status"].as_str()?;
    let url = row["web_url"].as_str()?;
    if status.chars().chain(url.chars()).any(char::is_control) {
        return None;
    }
    Some((
        format!("{id} {status} {url}"),
        matches!(
            status,
            "success" | "failed" | "canceled" | "skipped" | "manual"
        ),
    ))
}

fn watch(args: &[String]) -> Result<(), &'static str> {
    let usage =
        "Usage: watch-pipeline (gitlab <mr> <pushed_sha> | github <pr>) [interval_sec] [max_iters]";
    let [forge, id, rest @ ..] = args else {
        return Err(usage);
    };
    if !matches!(forge.as_str(), "github" | "gitlab") || !positive(id) {
        return Err(usage);
    }
    let (sha, rest) = if forge == "gitlab" {
        match rest {
            [sha, tail @ ..]
                if matches!(sha.len(), 40 | 64)
                    && sha
                        .bytes()
                        .all(|c| c.is_ascii_digit() || matches!(c, b'a'..=b'f')) =>
            {
                (sha.as_str(), tail)
            }
            _ => return Err("GitLab requires the full pushed commit SHA after the MR number"),
        }
    } else {
        ("", rest)
    };
    let interval = rest.first().map_or("60", String::as_str);
    let limit = rest.get(1).map_or("120", String::as_str);
    if rest.len() > 2 || !positive(interval) || !positive(limit) {
        return Err("Invalid interval or max_iters: expected positive integers");
    }
    if std::env::var("DELIVER_WATCH_DRY_RUN").as_deref() == Ok("1") {
        println!("DRY_RUN: {forge} {id} interval={interval} max={limit}");
        return Ok(());
    }
    if forge == "github" {
        if doctor::which("gh").is_none() {
            return Err("Missing required CLI for GitHub pipeline watch: gh");
        }
        let _ =
            runner::remote_command(&["gh", "pr", "checks", id, "--watch", "--interval", interval])
                .exec();
        return Err("Cannot start gh");
    }
    if doctor::which("glab").is_none() {
        return Err("Missing required CLI for GitLab pipeline watch: glab");
    }
    let path = format!("projects/:fullpath/merge_requests/{id}/pipelines");
    let delay = Duration::from_secs(interval.parse().map_err(|_| usage)?);
    let polls = limit.parse::<u64>().map_err(|_| usage)?;
    let mut last = String::new();
    let mut errors = 0;
    for poll in 0..polls {
        if poll > 0 {
            thread::sleep(delay);
        }
        let result = runner::separate(
            runner::remote_command(&["glab", "api", &path]),
            Duration::from_secs(60),
        )
        .ok()
        .filter(|(o, _)| o.code == Some(0))
        .and_then(|(o, _)| latest(&o.data, sha));
        match result {
            Some((line, true)) => {
                println!("{line}");
                return Ok(());
            }
            Some((line, false)) => {
                last = line;
                errors = 0;
            }
            None => {
                errors += 1;
                if errors == 3 {
                    return Err("GitLab pipeline watch failed after 3 consecutive API errors");
                }
            }
        }
    }
    println!("timeout: {last}");
    Ok(())
}

fn positive(s: &str) -> bool {
    !s.starts_with('0') && s.bytes().all(|c| c.is_ascii_digit()) && s.parse::<u64>().is_ok()
}

pub fn run(args: &[String]) -> i32 {
    match watch(args) {
        Ok(()) => 0,
        Err(msg) => {
            eprintln!("{msg}");
            1
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_latest_matching_pipeline_counts() {
        let data = br#"[{"sha":"a","id":11,"status":"running","web_url":"u"},{"sha":"b","id":20,"status":"success","web_url":"v"},{"sha":"a","id":2,"status":"failed","web_url":"w"}]"#;
        assert_eq!(latest(data, "a"), Some(("11 running u".into(), false)));
        assert_eq!(latest(data, "b"), Some(("20 success v".into(), true)));
        assert_eq!(latest(data, "c"), Some((String::new(), false)));
    }
    #[test]
    fn malformed_evidence_is_an_error() {
        for data in [
            "null",
            "{}",
            r#"[{"id":1,"sha":"a"}]"#,
            r#"[{"id":1,"sha":"a","status":"failed","web_url":"x\ny"}]"#,
        ] {
            assert_eq!(latest(data.as_bytes(), "a"), None);
        }
    }
    #[test]
    fn invalid_arguments_never_launch_forge() {
        for args in [
            "github --help",
            "github 1 0",
            "github 1 1 01",
            "gitlab 1 deadbeef",
            "gitlab ../1",
            "github 1 18446744073709551616",
        ] {
            assert!(watch(
                &args
                    .split_whitespace()
                    .map(String::from)
                    .collect::<Vec<_>>()
            )
            .is_err());
        }
    }
}
