//! UserPromptSubmit is a standalone process. Its input selects a candidate,
//! never a transcript or an authorization source.
use super::{fields, parse, publication, read_latest, Answer};
use crate::{canonical::digest, event, plugin_root, state, storage, workspace, Result};
use serde_json::{json, Value};
use std::{
    env,
    path::{Path, PathBuf},
};

const RETRY: &str = "Deliver: no verified transition. Read deliver-engine next. If still waiting for this reply, run deliver-engine sync-chat after the host records the message.";
const SHIP: &str = "Deliver: recorded approve for gate_b. Run deliver-engine next in the linked worktree, then deliver-engine ship --flow <flow_id> --rev <revision> to publish and wait for CI now.";

fn matches(s: &Value, host: &str, sid: &str, answer: &Answer) -> bool {
    s["version"] == 2
        && s["mode"] == "enforce"
        && s["host"] == host
        && s["session_id"] == sid
        && matches!(
            s["step"].as_str(),
            Some("gate_a" | "gate_b" | "gate_contract" | "gate_spike")
        )
        && s["config"]["terminal_only"] != true
        && answer.code.as_deref().is_none_or(|code| {
            publication(s).is_ok_and(|p| digest(&fields(s, &p)).starts_with(code))
        })
}

fn candidate(cwd: &Path, host: &str, sid: &str, answer: &Answer) -> Option<(PathBuf, Value)> {
    let list = workspace::git(cwd, &["worktree", "list", "--porcelain", "-z"]).ok()?;
    let mut found = None;
    for dir in list
        .split('\0')
        .filter_map(|line| line.strip_prefix("worktree "))
    {
        let tree = Path::new(dir);
        let path = tree.join(".agents/deliver/state.json");
        if !tree.is_absolute() || path.canonicalize().ok().as_ref() != Some(&path) {
            continue;
        }
        let Ok(bytes) = workspace::read_regular(&path) else {
            continue;
        };
        let Ok(mut s) = serde_json::from_slice::<Value>(&bytes) else {
            continue;
        };
        // The publication token includes this worktree's origin.
        env::set_current_dir(tree).ok()?;
        if !matches(&s, host, sid, answer) {
            continue;
        }
        if found.is_some() {
            return None;
        }
        s.as_object_mut()?.remove("checksum");
        found = Some((tree.to_owned(), s));
    }
    found
}

fn handle(host: &str, payload: Value) -> Result<Option<String>> {
    if !matches!(host, "claude" | "codex")
        || payload["hook_event_name"] != "UserPromptSubmit"
        || !payload["agent_id"].is_null() && payload["agent_id"] != ""
        || !(payload["attachments"].is_null()
            || payload["attachments"].as_array().is_some_and(Vec::is_empty))
    {
        return Ok(None);
    }
    let Some(answer) = payload["prompt"].as_str().and_then(parse) else {
        return Ok(None);
    };
    let Some(sid) = payload["session_id"].as_str().filter(|v| !v.is_empty()) else {
        return Ok(None);
    };
    let Some(cwd) = payload["cwd"]
        .as_str()
        .map(Path::new)
        .filter(|v| v.is_absolute())
    else {
        return Ok(None);
    };
    let Some((tree, before)) = candidate(cwd, host, sid, &answer) else {
        return Ok(None);
    };
    env::set_current_dir(&tree).map_err(|_| "invalid_worktree")?;
    let _lock = storage::lock()?;
    let s = state::load(false)?;
    if s != before || !matches(&s, host, sid, &answer) {
        return Ok(None);
    }
    let reply = read_latest(&s)?;
    if reply.answer != answer {
        return Err("host_message_not_verified".into());
    }
    let step = state::field(&s, "step")?.to_owned();
    let result = event::record_chat_locked(s, reply, &plugin_root()?, false, &mut None)?;
    Ok(Some(if result["auto_publish"] == true {
        SHIP.to_owned()
    } else {
        format!("Deliver: recorded {} for {step}. Read deliver-engine next. No publication was requested.",answer.kind)
    }))
}

pub fn run(host: &str) -> Option<Value> {
    let message = serde_json::from_reader(std::io::stdin().lock())
        .map_err(|_| "invalid_json".to_owned())
        .and_then(|payload| handle(host, payload))
        .unwrap_or_else(|_| Some(RETRY.to_owned()))?;
    Some(
        json!({"hookSpecificOutput":{"hookEventName":"UserPromptSubmit","additionalContext":message}}),
    )
}

#[test]
#[ignore = "isolated host replay in hook_contract.py"]
fn replay() {
    let result = run(&env::var("TEST_HOST").unwrap());
    println!("HOOK {}", json!(result));
}
