//! UserPromptSubmit is a standalone process. Its input selects a candidate,
//! never a transcript or an authorization source.
use super::{fields, parse, publication, read_latest, Answer};
use crate::{canonical::digest, event, plugin_root, state, storage, workspace, Result};
use serde_json::{json, Value};
use std::{
    env,
    path::{Path, PathBuf},
    process::{Command, Stdio},
    time::{Duration, Instant},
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

// Codex can withhold the user turn until UserPromptSubmit closes its pipes.
// Pass only the expected decision and identifiers, never transcript contents.
// The child has no host pipes and cannot schedule another child.
fn defer(s: &Value, turn: &str, answer: &Answer) -> Result<()> {
    let request = json!({"state":digest(s),"turn":turn,"kind":answer.kind,"code":answer.code});
    let mut cmd = Command::new(crate::engine_path().map_err(|_| "missing_engine")?);
    #[cfg(not(test))]
    cmd.arg("codex-chat-followup");
    #[cfg(test)]
    cmd.env("TEST_CODEX_FOLLOWUP", "1")
        .args(["--ignored", "--exact", "chat::hook::replay"]);
    let mut child = cmd
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|_| "followup_unavailable")?;
    serde_json::to_writer(child.stdin.take().ok_or("missing_pipe")?, &request)
        .map_err(|_| "followup_unavailable".into())
}

pub(crate) fn followup() -> Result<()> {
    let req: Value =
        serde_json::from_reader(std::io::stdin().lock()).map_err(|_| "invalid_json")?;
    let turn = state::field(&req, "turn")?;
    let before = state::load(false)?;
    let sid = state::field(&before, "session_id")?;
    let answer = parse(state::field(&req, "kind")?).ok_or("invalid_answer")?;
    let answer = Answer {
        code: req["code"].as_str().map(str::to_owned),
        ..answer
    };
    if turn.is_empty()
        || req["state"] != digest(&before)
        || !matches(&before, "codex", sid, &answer)
    {
        return Err("stale_chat_decision".into());
    }
    // Never hold the workflow lock while waiting for disk I/O. The normal
    // commit path re-reads the receipt and checks the snapshot under lock.
    let deadline = Instant::now() + Duration::from_secs(3);
    for delay in [40, 80, 160, 240, 320, 400, 500, 500, 500] {
        std::thread::sleep(Duration::from_millis(delay));
        if Instant::now() >= deadline {
            break;
        }
        let Ok(reply) = read_latest(&before) else {
            continue;
        };
        if reply.turn_id.as_deref() != Some(turn) {
            continue;
        }
        if reply.answer != answer
            || !reply.valid
            || reply.stale
            || super::registered() != Some(true)
        {
            break;
        }
        let tree = env::current_dir().map_err(|_| "invalid_worktree")?;
        let Some((selected, current)) = candidate(&tree, "codex", sid, &answer) else {
            break;
        };
        if selected != tree || current != before {
            break;
        }
        env::set_current_dir(tree).map_err(|_| "invalid_worktree")?;
        let _lock = storage::lock()?;
        let s = state::load(false)?;
        if s != before {
            break;
        }
        event::record_chat_locked(s, reply, &plugin_root()?, false, &mut None)?;
        return Ok(());
    }
    Err("host_message_not_verified".into())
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
    let reply = read_latest(&s);
    if host == "codex" {
        if let Some(turn) = payload["turn_id"]
            .as_str()
            .filter(|v| !v.is_empty() && v.len() <= 128)
        {
            if reply.as_ref().ok().and_then(|r| r.turn_id.as_deref()) != Some(turn) {
                defer(&s, turn, &answer)?;
                return Ok(Some("Deliver: chat verification pending. Read deliver-engine next in the linked worktree. Only if still waiting after 3 seconds, run sync-chat once.".into()));
            }
        }
    }
    let reply = reply?;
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
    if env::var_os("TEST_CODEX_FOLLOWUP").is_some() {
        let _ = followup();
        return;
    }
    let result = run(&env::var("TEST_HOST").unwrap());
    println!("HOOK {}", json!(result));
}
