//! Only a previously recorded user message may authorize a gate decision.
pub mod hook;
use crate::{analysis::quote, canonical::digest, gate::plan, state::field, workspace, Result};
use serde_json::{json, Value};
#[cfg(not(test))]
use std::{
    ffi::{CStr, OsStr},
    os::unix::ffi::OsStrExt,
};
use std::{
    io::{BufRead, BufReader},
    os::unix::fs::MetadataExt,
    path::{Path, PathBuf},
    time::SystemTime,
};

pub fn codex_home() -> Option<PathBuf> {
    std::env::var_os("CODEX_HOME")
        .filter(|h| !h.is_empty())
        .map(PathBuf::from)
        .or_else(|| std::env::home_dir().map(|p| p.join(".codex")))
}
// Recognize the command forms emitted by both installers, including quoted paths.
// Other user hooks may coexist, but two Deliver readers must never share a prompt.
pub(crate) fn codex_gate(command: &str) -> bool {
    let mut args = command.split_ascii_whitespace().rev();
    let bare = |word: &str| word.trim_matches(['\'', '"']).to_owned();
    if args.next().is_none_or(|s| bare(s) != "codex") {
        return false;
    }
    let Some(action) = args.next().map(bare) else {
        return false;
    };
    action.ends_with("/chat-gate.py")
        || action == "chat-gate"
            && args
                .next()
                .is_some_and(|p| bare(p).ends_with("/deliver-engine"))
}

pub(crate) fn registered_command(path: &Path, command: &str) -> Option<bool> {
    let doc =
        crate::profile::strict(&String::from_utf8(workspace::read_regular(path).ok()?).ok()?)?;
    let mut count = 0;
    for group in doc["hooks"]["UserPromptSubmit"].as_array()? {
        for hook in group["hooks"].as_array()? {
            if hook["type"] != "command" {
                continue;
            }
            let registered = hook["command"].as_str()?;
            if registered == command {
                count += 1;
            } else if codex_gate(registered) {
                return Some(false);
            }
        }
    }
    Some(count == 1)
}

// Pinned profiles and older registrations use the physical release path.
// Only accept the stable skill command when it resolves to this exact engine.
pub(crate) fn codex_command(binary: &Path) -> Option<String> {
    let direct = format!("{} chat-gate codex", quote(binary.to_str()?));
    if let Some(home) = codex_home() {
        let link = home.join("skills/deliver/bin/deliver-engine");
        if link.is_absolute()
            && link.canonicalize().ok().as_deref() == Some(binary)
            && registered_command(&home.join("hooks.json"), &direct) != Some(true)
        {
            return Some(format!("{} chat-gate codex", quote(link.to_str()?)));
        }
    }
    Some(direct)
}

fn registered() -> Option<bool> {
    let command = codex_command(&crate::engine_path().ok()?)?;
    registered_command(&codex_home()?.join("hooks.json"), &command)
}

pub fn fields(s: &Value, p: &Value) -> Value {
    let mut fields: Vec<_> = [
        "flow_id",
        "revision",
        "step",
        "host",
        "session_id",
        "snapshot",
        "spec_hash",
        "contract_hash",
        "diff_base",
    ]
    .iter()
    .map(|k| &s[*k])
    .collect();
    if s["plugin_version"].as_str().is_some_and(|v| !v.is_empty()) {
        fields.push(&s["config"]);
    }
    if !p.is_null() {
        fields.push(p);
    }
    json!(fields)
}
fn prompts(s: &Value) -> Value {
    let (ru, en) = match s["step"].as_str() {
        Some("gate_spike") => ("Принять прототип?", "Approve the prototype?"),
        Some("gate_contract") => ("Согласовать контракт?", "Approve the contract?"),
        Some("gate_a") => ("Согласовать спецификацию?", "Approve the specification?"),
        _ if s["config"]["auto_publish"] == true => (
            "Принять изменения и опубликовать их?",
            "Approve and publish the changes?",
        ),
        _ => ("Принять изменения?", "Approve the changes?"),
    };
    json!({"ru":format!("{ru} (да/нет)"),"en":format!("{en} (yes/no)")})
}
pub fn offer(s: &Value, out: &mut Value) -> Result<()> {
    if s["session_id"].as_str().is_none_or(str::is_empty) || s["config"]["terminal_only"] == true {
        return Ok(());
    }
    if s["host"] != "claude" && !(s["host"] == "codex" && registered() == Some(true)) {
        return Ok(());
    }
    out["chat_binding"] = json!(digest(&json!([
        s["main"],
        s["worktree"],
        fields(s, &out["publication_plan"])
    ])));
    out["chat_replies"] = json!({"approve":"да","reject":"нет"});
    out["chat_prompts"] = prompts(s);
    out["reason"] = json!("awaiting_chat_decision");
    Ok(())
}

// HOME and CODEX_HOME are caller-controlled. Locate receipts using the OS account.
#[cfg(test)]
fn account() -> Option<(PathBuf, u32)> {
    let home = PathBuf::from(std::env::var_os("HOME")?);
    let uid = home.metadata().ok()?.uid();
    Some((home, uid))
}

#[cfg(not(test))]
fn account() -> Option<(PathBuf, u32)> {
    let mut buffer = vec![0u8; 65536];
    let mut pwd = std::mem::MaybeUninit::<libc::passwd>::uninit();
    let mut ptr = std::ptr::null_mut();
    // SAFETY: getpwuid_r writes into pwd and buffer. Copy pw_dir before they expire.
    unsafe {
        let uid = libc::getuid();
        if libc::getpwuid_r(
            uid,
            pwd.as_mut_ptr(),
            buffer.as_mut_ptr().cast(),
            buffer.len(),
            &mut ptr,
        ) != 0
            || ptr.is_null()
            || (*ptr).pw_dir.is_null()
        {
            return None;
        }
        Some((
            PathBuf::from(OsStr::from_bytes(CStr::from_ptr((*ptr).pw_dir).to_bytes())),
            uid,
        ))
    }
}
fn transcript(home: &Path, uid: u32, codex: bool, sid: &str) -> Option<std::fs::File> {
    if sid.is_empty()
        || sid.len() > 128
        || !sid
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
    {
        return None;
    }
    let mut dirs = vec![home.join(if codex {
        ".codex/sessions"
    } else {
        ".claude/projects"
    })];
    for _ in 0..if codex { 3 } else { 1 } {
        let mut next = Vec::new();
        for dir in dirs {
            if dir.canonicalize().ok()? != dir {
                return None;
            }
            for entry in dir.read_dir().ok()? {
                let e = entry.ok()?;
                if e.file_type().ok()?.is_dir() {
                    next.push(e.path());
                }
            }
        }
        dirs = next;
    }
    let mut found = None;
    for dir in dirs {
        for entry in dir.read_dir().ok()? {
            let entry = entry.ok()?;
            let name = entry.file_name();
            let name = name.to_str()?;
            if if codex {
                name.starts_with("rollout-") && name.ends_with(&format!("-{sid}.jsonl"))
            } else {
                name == format!("{sid}.jsonl")
            } {
                if found.is_some() {
                    return None;
                }
                found = Some(entry.path());
            }
        }
    }
    let path = found?;
    if path.canonicalize().ok()? != path {
        return None;
    }
    let f = workspace::regular(&path).ok()?;
    let meta = f.metadata().ok()?;
    (meta.uid() == uid && meta.mode() & 0o022 == 0).then_some(f)
}
fn asked(text: &str, questions: &Value) -> bool {
    let lines: Vec<_> = text
        .lines()
        .map(str::trim)
        .filter(|v| !v.is_empty())
        .collect();
    questions.as_object().unwrap().values().any(|q| {
        let (question, choices) = q.as_str().unwrap().rsplit_once(' ').unwrap();
        let (yes, no) = choices.trim_matches(['(', ')']).split_once('/').unwrap();
        [question.to_owned(), format!("**{question}**")]
            .iter()
            .any(|title| {
                lines.ends_with(&[title, yes, no])
                    || lines.last() == Some(&format!("{title} {choices}").as_str())
            })
    })
}
fn bindings(text: &str, wrapped: bool, binding: &str, offered: &mut bool, asked: &mut bool) {
    for line in text.lines().filter(|v| v.contains("chat_binding")) {
        let Ok(view) = serde_json::from_str::<Value>(line) else {
            continue;
        };
        if let Some(key) = view.get("chat_binding") {
            *offered = key == binding;
            *asked = false;
        } else if !wrapped && view["exit_code"] == 0 && view["chunk_id"].is_string() {
            if let Some(output) = view["output"].as_str() {
                bindings(output, true, binding, offered, asked);
            }
        }
    }
}
fn parts(v: &Value) -> &[Value] {
    v.as_array()
        .map(Vec::as_slice)
        .unwrap_or_else(|| std::slice::from_ref(v))
}
fn text<'a>(v: &'a Value, kind: &str) -> &'a str {
    if let Some(value) = v.as_str() {
        return value;
    }
    if v.as_array().is_some_and(|a| a.len() == 1) && v[0]["type"] == kind {
        return v[0]["text"].as_str().unwrap_or("");
    }
    ""
}

fn verify(s: &Value, p: &Value, home: &Path, uid: u32) -> Option<bool> {
    let rows = s["journal"].as_array()?;
    let e = &rows.last()?["evidence"];
    let receipt = e["receipt"].as_str()?;
    let sid = e["decision_session"].as_str()?;
    let revision = rows.len().checked_sub(2)?;
    let start = &rows[revision]["at"];
    let mut gate = s.clone();
    gate["step"] = json!("gate_b");
    gate["revision"] = json!(revision);
    gate["session_id"] = json!(sid);
    let reply = message(&gate, p, start, Some(receipt), home, uid)?;
    Some(reply.answer.kind == "approve" && reply.valid && !reply.stale)
}

#[derive(PartialEq)]
struct Answer {
    kind: &'static str,
    code: Option<String>,
}

fn parse(text: &str) -> Option<Answer> {
    static PATTERN: std::sync::LazyLock<regex::Regex> = std::sync::LazyLock::new(|| {
        regex::Regex::new(r"^(да|yes|approve|нет|no|reject)(?:[ \t]+([a-f0-9]{6}))?$").unwrap()
    });
    let msg = text.trim().to_lowercase();
    let m = PATTERN.captures(&msg)?;
    Some(Answer {
        kind: if matches!(&m[1], "да" | "yes" | "approve") {
            "approve"
        } else {
            "reject"
        },
        code: m.get(2).map(|v| v.as_str().to_owned()),
    })
}

#[derive(PartialEq)]
pub struct Reply {
    turn_id: Option<String>,
    answer: Answer,
    sync_root: Option<PathBuf>,
    receipt: String,
    plan: Value,
    stale: bool,
    valid: bool,
}

fn message(
    gate: &Value,
    p: &Value,
    after: &Value,
    receipt: Option<&str>,
    home: &Path,
    uid: u32,
) -> Option<Reply> {
    let s = gate;
    let sid = s["session_id"].as_str()?;
    let host = s["host"].as_str()?;
    if !matches!(host, "codex" | "claude") {
        return None;
    }
    let codex = host == "codex";
    let file = transcript(home, uid, codex, sid)?;
    let time = |v: &Value| chrono::DateTime::parse_from_rfc3339(v.as_str()?).ok();
    let start = time(after)?;
    let questions = prompts(gate);
    let fields = fields(gate, p);
    let binding = digest(&json!([s["main"], s["worktree"], fields]));
    let code = digest(&fields);
    let scope = |cwd: &Value| cwd == &s["main"] || cwd == &s["worktree"];
    let (mut seen, mut local, mut offered, mut question, mut found) =
        (!codex, !codex, false, false, None);
    let mut turn_id = None;
    let mut reader = BufReader::new(file);
    let mut line = String::new();
    loop {
        line.clear();
        if reader.read_line(&mut line).ok()? == 0 || !line.ends_with('\n') {
            break;
        }
        let row: Value = serde_json::from_str(&line).ok()?;
        let (role, content) = if codex {
            let item = &row["payload"];
            if row["type"] == "session_meta" {
                if item["id"] != sid || !Path::new(item["cwd"].as_str()?).is_absolute() {
                    return None;
                }
                seen = true;
                local = scope(&item["cwd"]);
                continue;
            }
            if row["type"] == "turn_context"
                || (row["type"] == "event_msg" && item["type"] == "task_started")
            {
                turn_id = item["turn_id"].as_str().map(str::to_owned);
            }
            if row["type"] != "response_item" || !seen {
                continue;
            }
            match item["type"].as_str() {
                Some("function_call_output" | "custom_tool_call_output") => {
                    ("tool", &item["output"])
                }
                Some("message") if matches!(item["role"].as_str(), Some("assistant" | "user")) => {
                    (item["role"].as_str()?, item.get("content")?)
                }
                _ => continue,
            }
        } else {
            if row["sessionId"] != sid
                || row["isSidechain"] == true
                || row["isMeta"] == true
                || !matches!(row["type"].as_str(), Some("assistant" | "user"))
                || row["message"]["role"] != row["type"]
            {
                continue;
            }
            let content = row["message"].get("content")?;
            if !scope(&row["cwd"]) {
                ("outside", content)
            } else if row["type"] == "user"
                && content
                    .as_array()
                    .is_some_and(|a| !a.is_empty() && a.iter().all(|v| v["type"] == "tool_result"))
            {
                ("tool", content)
            } else {
                (row["type"].as_str()?, content)
            }
        };
        let at = time(&row["timestamp"])?;
        if at <= start || at > chrono::DateTime::<chrono::Utc>::from(SystemTime::now()) {
            continue;
        }
        if role == "outside" {
            if receipt.is_none() && row["type"] == "user" {
                found = None;
            }
            offered = false;
            question = false;
            continue;
        }
        if role == "tool" {
            for block in parts(content) {
                for part in parts(if codex { block } else { block.get("content")? }) {
                    if let Some(output) = part.as_str().or_else(|| part["text"].as_str()) {
                        bindings(output, false, &binding, &mut offered, &mut question);
                    }
                }
            }
            continue;
        }
        let message = text(
            content,
            if !codex {
                "text"
            } else if role == "user" {
                "input_text"
            } else {
                "output_text"
            },
        );
        if role == "assistant" {
            question = offered && asked(message, &questions);
            continue;
        }
        // A new user turn supersedes even a valid answer. Only publication
        // replay may look up a specific, already committed receipt.
        let key = digest(&json!([host, sid, row["timestamp"], message]));
        if receipt.is_none_or(|r| r == key) {
            found = None;
            if local || offered {
                found = parse(message).map(|answer| Reply {
                    turn_id: turn_id.clone(),
                    receipt: key,
                    plan: p.clone(),
                    stale: answer.code.as_deref().is_some_and(|v| v != &code[..6]),
                    valid: question || answer.code.is_some(),
                    answer,
                    sync_root: None,
                });
            }
        }
        offered = false;
        question = false;
    }
    found
}

fn publication(s: &Value) -> Result<Value> {
    if s["step"] == "gate_b" && s["config"]["auto_publish"] == true {
        plan(s)
    } else {
        Ok(Value::Null)
    }
}
pub fn latest(s: &Value, root: &Path) -> Result<Reply> {
    let sid = crate::budget::session(s);
    if s["mode"] != "enforce"
        || !matches!(
            s["step"].as_str(),
            Some("gate_a" | "gate_b" | "gate_spike" | "gate_contract")
        )
        || s["config"]["terminal_only"] == true
        || sid.is_empty()
        || s["session_id"] != sid
        || !(s["host"] == "claude" || s["host"] == "codex" && registered() == Some(true))
    {
        return Err("no_bound_chat_decision".into());
    }
    let mut reply = read_latest(s)?;
    reply.sync_root = Some(root.to_owned());
    Ok(reply)
}

fn read_latest(s: &Value) -> Result<Reply> {
    let p = publication(s)?;
    account()
        .and_then(|(home, uid)| {
            message(
                s,
                &p,
                &s["journal"].as_array()?.last()?["at"],
                None,
                &home,
                uid,
            )
        })
        .ok_or_else(|| "host_message_not_verified".into())
}
impl Reply {
    pub fn kind(&self) -> &'static str {
        self.answer.kind
    }
    pub fn witness(&self, s: &Value, e: &mut Value) -> Result<()> {
        if self.stale {
            return Err("stale_chat_decision".into());
        }
        // sync-chat must still have its CLI session and hook registration.
        // A prompt hook instead gets the session from the verified host event.
        let current = match &self.sync_root {
            Some(root) => latest(s, root)?,
            None => read_latest(s)?,
        };
        if !self.valid
            || &current != self
            || s["journal"]
                .as_array()
                .ok_or("invalid_journal")?
                .iter()
                .any(|r| r["evidence"]["receipt"] == self.receipt)
        {
            return Err("host_message_not_verified".into());
        }
        e["receipt"] = json!(self.receipt);
        e["decision_session"] = s["session_id"].clone();
        if self.kind() == "approve" && s["step"] == "gate_b" && s["config"]["auto_publish"] == true
        {
            e["publication_plan"] = self.plan.clone();
        }
        Ok(())
    }
}
pub fn authorized(s: &Value) -> Result<bool> {
    let row = s["journal"]
        .as_array()
        .and_then(|a| a.last())
        .ok_or("invalid_journal")?;
    if s["mode"] != "enforce"
        || s["config"]["auto_publish"] != true
        || s["config"]["terminal_only"] == true
        || row["source"] != "chat_hook"
        || row["step"] != "gate_b"
        || row["type"] != "approve"
        || row["next_step"] != "publish"
    {
        return Ok(false);
    }
    let p = plan(s)?;
    if row["evidence"]["publication_plan"] != p || field(&row["evidence"], "receipt").is_err() {
        return Ok(false);
    }
    Ok(account().and_then(|(home, uid)| verify(s, &p, &home, uid)) == Some(true))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{fs, os::unix::fs::PermissionsExt};

    #[test]
    fn only_a_bound_receipt_can_enable_publication() {
        let home = std::env::temp_dir()
            .canonicalize()
            .unwrap()
            .join(format!("deliver-receipt-{}", std::process::id()));
        fs::create_dir(&home).unwrap();
        let uid = home.metadata().unwrap().uid();
        let p = json!({"message":"approved"});
        for host in ["codex", "claude"] {
            let codex = host == "codex";
            let path = home.join(if codex {
                ".codex/sessions/2026/01/01/rollout-demo-sid.jsonl"
            } else {
                ".claude/projects/demo/sid.jsonl"
            });
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            let at = "2026-01-02T00:00:00Z";
            let receipt = digest(&json!([host, "sid", at, "да"]));
            let mut s = json!({"host":host,"main":"/main","worktree":"/work","session_id":"sid","step":"gate_b","revision":0,
                "config":{"auto_publish":true},"journal":[{"at":"2026-01-01T00:00:00Z"},{"evidence":{"receipt":receipt,"decision_session":"sid"}}]});
            let binding = digest(&json!(["/main", "/work", fields(&s, &p)]));
            let output = json!({"chat_binding":binding}).to_string();
            let question = prompts(&s)["ru"].clone();
            let mut rows = if codex {
                vec![
                    json!({"type":"session_meta","payload":{"id":"sid","cwd":"/main"}}),
                    json!({"timestamp":at,"type":"response_item","payload":{"type":"function_call_output","output":json!({"chunk_id":"1","exit_code":0,"output":output}).to_string()}}),
                    json!({"timestamp":at,"type":"response_item","payload":{"type":"message","role":"assistant","content":question}}),
                    json!({"timestamp":at,"type":"response_item","payload":{"type":"message","role":"user","content":"да"}}),
                ]
            } else {
                vec![
                    json!({"timestamp":at,"sessionId":"sid","cwd":"/work","type":"user","message":{"role":"user","content":[{"type":"tool_result","content":output}]}}),
                    json!({"timestamp":at,"sessionId":"sid","cwd":"/work","type":"assistant","message":{"role":"assistant","content":question}}),
                    json!({"timestamp":at,"sessionId":"sid","cwd":"/work","type":"user","message":{"role":"user","content":"да"}}),
                ]
            };
            let save = |rows: &[Value]| {
                fs::write(
                    &path,
                    rows.iter().map(|r| format!("{r}\n")).collect::<String>(),
                )
                .unwrap();
                fs::set_permissions(&path, fs::Permissions::from_mode(0o600)).unwrap();
            };
            save(&rows);
            s["step"] = json!("publish");
            s["revision"] = json!(1);
            assert_eq!(verify(&s, &p, &home, uid), Some(true));
            assert_ne!(
                verify(&s, &json!({"message":"edited"}), &home, uid),
                Some(true)
            );
            assert_ne!(verify(&s, &p, &home, uid + 1), Some(true));
            fs::set_permissions(&path, fs::Permissions::from_mode(0o622)).unwrap();
            assert_ne!(verify(&s, &p, &home, uid), Some(true));
            rows.remove(rows.len() - 2);
            save(&rows);
            assert_ne!(verify(&s, &p, &home, uid), Some(true));
        }
        fs::remove_dir_all(home).unwrap();
    }
}
