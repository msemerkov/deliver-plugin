//! Read-only CI observation. Only fixed forge queries are constructed by the adapters.
use crate::{
    github, gitlab, runner,
    state::{field, sha},
    Result,
};
use regex::Regex;
use serde_json::Value;
use std::{sync::LazyLock, time::Duration};

pub type Api<'a> = dyn FnMut(&[&str]) -> Result<Value> + 'a;

pub fn read(args: &[&str]) -> Result<Value> {
    static TEMPORARY: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?i)http (408|429|500|502|503|504)\b|connection reset by peer|i/o timeout|tls handshake timeout|temporary failure in name resolution|context deadline exceeded").unwrap()
    });
    let retry = match args {
        ["gh", "pr", "view" | "checks" | "list", ..] | ["gh", "run", "list", ..] => true,
        ["gh", "api", "graphql", "-f", query, ..] if *query == github::QUERY => true,
        ["gh", "api", path] if path.starts_with("repos/") => true,
        ["glab", "api", path] if path.starts_with("projects/:fullpath/") => false,
        _ => return Err("unsupported_forge_read".into()),
    };
    let failed = || format!("{} {} failed; verify remote state", args[0], args[1]);
    for attempt in 0..3 {
        let cmd = runner::remote_command(args);
        let (out, stderr) = runner::separate(cmd, Duration::from_secs(90)).map_err(|_| failed())?;
        if out.code == Some(0)
            || (matches!(out.code, Some(1 | 8))
                && args.starts_with(&["gh", "pr", "checks"])
                && out.data.iter().find(|c| !c.is_ascii_whitespace()) == Some(&b'['))
        {
            return serde_json::from_slice(&out.data).map_err(|_| "invalid forge response".into());
        }
        if !retry
            || attempt == 2
            || (out.code.is_some() && !TEMPORARY.is_match(&String::from_utf8_lossy(&stderr)))
        {
            break;
        }
        std::thread::sleep(Duration::from_secs(1 << attempt));
    }
    Err(failed())
}
pub fn verify_origin(s: &Value) -> Result<()> {
    let binding = s["publication"].get("binding");
    let saved = s.get("ci_origin");
    // Older manual publications have no trusted origin to compare against.
    if binding.is_some() || saved.is_some() {
        let current = crate::gate::origin_hash()?;
        if binding.is_some_and(|b| b[5] != current) || saved.is_some_and(|v| v != &current) {
            return Err("publication_origin_changed".into());
        }
    }
    Ok(())
}
pub fn observe(s: &Value) -> Result<Value> {
    let mut actions = github::Actions::default();
    let mut result = observe_actions(s, &mut actions)?;
    if s.get("claim").is_some()
        && result["status"] == "success"
        && crate::ready::ci_retry::check_history(
            s,
            &actions,
            &result,
            &mut s["publication"]["ci_retries"].clone(),
        )?
    {
        result["status"] = Value::from("running");
    }
    Ok(result)
}
#[cfg(test)]
fn query(s: &Value, api: &mut Api) -> Result<Value> {
    query_actions(s, api, &mut github::Actions::default())
}
pub fn observe_actions(s: &Value, actions: &mut github::Actions) -> Result<Value> {
    verify_origin(s)?;
    let result = query_actions(s, &mut read, actions)?;
    verify_origin(s)?;
    Ok(result)
}
fn query_actions(s: &Value, api: &mut Api, actions: &mut github::Actions) -> Result<Value> {
    if !sha(&s["pushed_sha"], true)
        || field(s, "mr_id")?.is_empty()
        || !field(s, "mr_id")?.bytes().all(|c| c.is_ascii_digit())
    {
        return Err("invalid publication reference".into());
    }
    match s["forge"].as_str() {
        Some("github") => github::observe(s, api, actions),
        Some("gitlab") => gitlab::observe(s, api),
        _ => Err("unsupported forge".into()),
    }
}
pub fn required(s: &Value) -> Result<std::collections::BTreeSet<String>> {
    crate::config::ci(&s["config"])?;
    Ok(s["config"]["required_checks"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .map(str::to_owned)
        .collect())
}
pub fn outcome(s: &mut Value, e: &Value) -> Result<()> {
    if let Some(pr) = e["pr_status"].as_str().filter(|v| !v.is_empty()) {
        if !matches!(pr, "open" | "closed" | "merged")
            || (pr == "merged") != e["merged_at"].as_str().is_some_and(|v| !v.is_empty())
        {
            return Err("invalid_merge_evidence".into());
        }
        s["pr_status"] = e["pr_status"].clone();
        if pr == "merged" {
            s["merged_at"] = e["merged_at"].clone()
        } else {
            s.as_object_mut().unwrap().remove("merged_at");
        }
    }
    Ok(())
}

#[cfg(test)]
mod adapters;

#[cfg(test)]
fn play(request: &Value) -> Result<Value> {
    let mut tape = request["tape"].as_array().unwrap().iter();
    let result = query(&request["state"], &mut |args| {
        let row = tape.next().expect("unrecorded request");
        assert_eq!(row["args"], serde_json::json!(args));
        if let Some(err) = row["error"].as_str() {
            return Err(err.to_owned());
        }
        Ok(row["data"].clone())
    });
    assert!(tape.next().is_none(), "unused response");
    result
}

#[test]
#[ignore = "launched with recorded responses by ci_contract.py"]
fn replay() {
    let request: Value = serde_json::from_reader(std::io::stdin()).unwrap();
    let result = play(&request);
    println!("REPLAY {}", serde_json::to_string(&result).unwrap());
}
