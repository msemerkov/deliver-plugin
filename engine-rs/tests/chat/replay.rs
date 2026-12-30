use crate::{test_bounded as bounded, test_hash::digest, test_sandbox::Sandbox};
use serde_json::{json, Value};
use std::{
    fs,
    io::{Seek, Write},
    os::unix::fs::{symlink, PermissionsExt},
    path::PathBuf,
    process::Command,
};
mod expected;
mod shared;
use shared::Gate;
fn binary() -> PathBuf {
    crate::engine_path().unwrap()
}
fn command(t: &Gate) -> Command {
    let mut cmd = t.s.base(binary().to_str().unwrap());
    if t.host == "codex" {
        cmd.env_remove("DELIVER_SESSION_ID")
            .env("CODEX_THREAD_ID", &t.sid);
    } else {
        cmd.env("DELIVER_SESSION_ID", &t.sid);
    }
    cmd
}
fn replay(mut cmd: Command, name: &str, prefix: &str, input: Value) -> Value {
    let mut file = bounded::capture();
    write!(file, "{input}").unwrap();
    file.rewind().unwrap();
    cmd.stdin(file);
    let out = bounded::output(cmd.args(["--ignored", "--nocapture", "--exact", name]), 30);
    assert!(out.status.success() && out.stderr.is_empty(), "{out:?}");
    let text = String::from_utf8(out.stdout).unwrap();
    serde_json::from_str(
        text.lines()
            .find_map(|s| s.strip_prefix(prefix))
            .unwrap_or_else(|| panic!("{text}")),
    )
    .unwrap()
}
fn invoke(t: &Gate, args: &[&str]) -> Value {
    replay(
        command(t),
        "publication_replay",
        "PUBLICATION ",
        json!(args),
    )
}
fn start(host: &'static str, options: Value) -> Gate {
    Gate::start(host, "primary".into(), options)
}
fn normal() -> Gate {
    start("claude", json!({}))
}
fn state(t: &Gate) -> Value {
    let mut v: Value = serde_json::from_slice(&t.raw()).unwrap();
    let sum = v.as_object_mut().unwrap().remove("checksum").unwrap();
    assert_eq!(sum, digest(&v));
    v
}
fn deny(t: &Gate, reason: &str) {
    let before = t.raw();
    let out = invoke(t, &["sync-chat"]);
    assert_eq!(out["reason"], reason, "{out}");
    assert_eq!(t.raw(), before);
}
fn unverified(t: &Gate) {
    deny(t, "host_message_not_verified");
}
fn accepted(t: &Gate, kind: &str) -> Value {
    let s = state(t);
    assert_eq!(s["revision"], t.view["revision"].as_u64().unwrap() + 1);
    let row = s["journal"].as_array().unwrap().last().unwrap();
    assert_eq!(row["source"], "chat_hook");
    assert_eq!(row["type"], kind);
    assert_eq!(row["event_id"], format!("chat-{}", t.view["revision"]));
    assert_eq!(row["evidence"]["decision_session"], t.sid);
    assert_eq!(row["evidence"]["receipt"].as_str().unwrap().len(), 64);
    assert!(!s.as_object().unwrap().contains_key("publication"));
    t.s.assert_main_intact();
    s
}
fn accept(t: &Gate, kind: &str, args: &[&str]) -> Value {
    let before = state(t);
    let out = invoke(t, args);
    let s = accepted(t, kind);
    assert_eq!(out, expected::verified(t, &before, &s, kind));
    deny(t, "no_bound_chat_decision");
    out
}
#[test]
fn test_auto_publish_receipt() {
    let t = start("claude", json!({"auto_publish":true,"message":"fix demo"}));
    t.record("ДА", "ru");
    assert_eq!(accept(&t, "approve", &["sync-chat"])["auto_publish"], true);
}
#[test]
fn test_codex_reject() {
    let t = start("codex", json!({}));
    t.record("no", "en");
    assert_eq!(
        accept(&t, "reject", &["sync-chat", "--compact"])["step"],
        "implement"
    );
}
fn code(t: &Gate, previous: bool) -> (String, String) {
    let s = state(t);
    let mut fields = json!([
        s["flow_id"],
        s["revision"],
        s["step"],
        s["host"],
        s["session_id"],
        s["snapshot"],
        s["spec_hash"],
        s["contract_hash"],
        s["diff_base"],
        s["config"]
    ]);
    if previous {
        let current = digest(&fields);
        for rev in (0..s["revision"].as_u64().unwrap()).rev() {
            fields[1] = json!(rev);
            if digest(&fields)[..6] != current[..6] {
                break;
            }
        }
    }
    (
        digest(&fields)[..6].to_uppercase(),
        digest(&json!([s["main"], s["worktree"], fields])),
    )
}
#[test]
fn test_code_and_stale_code() {
    let t = normal();
    let current = code(&t, false).0;
    t.record(
        if current == "000000" {
            "reject 111111"
        } else {
            "reject 000000"
        },
        "",
    );
    deny(&t, "stale_chat_decision");
    t.record(&format!("approve {}", current.to_lowercase()), "");
    accept(&t, "approve", &["sync-chat"]);
}
#[test]
fn test_unbound() {
    let mut t = normal();
    t.record("yes", "");
    unverified(&t);
    t.record("да", "Согласовать спецификацию? (да/нет)");
    unverified(&t);
    t.view["chat_binding"] = json!("0".repeat(64));
    t.record("да", "ru");
    unverified(&t);
}
#[test]
fn test_superseded() {
    let t = normal();
    t.record("да", "ru");
    t.record("подожди", "");
    unverified(&t);
    t.record("yes", "");
    unverified(&t);
}
#[test]
fn test_new_turn_during_snapshot() {
    let t = normal();
    let transcript = t.record("да", "ru");
    let old = fs::read(&transcript).unwrap();
    t.record("отмена", "");
    let updated = fs::read(&transcript).unwrap();
    let pending = t.s.root.join("pending");
    fs::rename(&transcript, &pending).unwrap();
    fs::write(&transcript, old).unwrap();
    fs::set_permissions(&transcript, fs::Permissions::from_mode(0o600)).unwrap();
    let wrapper = t.s.root.join("tools/git");
    let git = fs::read_link(&wrapper).unwrap();
    fs::remove_file(&wrapper).unwrap();
    fs::write(
        &wrapper,
        r#"#!/bin/sh
case " $* " in
 *" ls-files "*) if test -f "$PENDING"; then /bin/mv "$PENDING" "$TRANSCRIPT"; fi ;;
esac
exec "$REAL_GIT" "$@"
"#,
    )
    .unwrap();
    fs::set_permissions(&wrapper, fs::Permissions::from_mode(0o700)).unwrap();
    let before = t.raw();
    let mut cmd = command(&t);
    cmd.env("REAL_GIT", git)
        .env("TRANSCRIPT", &transcript)
        .env("PENDING", pending);
    let out = replay(
        cmd,
        "publication_replay",
        "PUBLICATION ",
        json!(["sync-chat"]),
    );
    assert_eq!(fs::read(transcript).unwrap(), updated);
    assert_eq!(out["reason"], "host_message_not_verified");
    assert_eq!(t.raw(), before);
}
fn edit_last(path: &std::path::Path, key: &str, v: Value) {
    let text = fs::read_to_string(path).unwrap();
    let (prev, last) = text.trim_end().rsplit_once('\n').unwrap();
    let mut row: Value = serde_json::from_str(last).unwrap();
    row[key] = v;
    fs::write(path, format!("{prev}\n{row}\n")).unwrap();
}
#[test]
fn test_outside_user() {
    let t = normal();
    t.record("да", "ru");
    let path = t.record("нет", "");
    edit_last(&path, "cwd", json!(t.s.root));
    unverified(&t);
}
#[test]
fn test_old_future_and_partial() {
    let t = normal();
    let path = t.record("да", "ru");
    let text = fs::read_to_string(&path).unwrap();
    for stamp in [
        state(&t)["journal"].as_array().unwrap().last().unwrap()["at"].clone(),
        json!("2099-01-01T00:00:00Z"),
        json!("2026-01-01T00:00:00"),
    ] {
        edit_last(&path, "timestamp", stamp);
        unverified(&t);
    }
    fs::write(path, text.trim_end()).unwrap();
    unverified(&t);
}
#[test]
fn test_untrusted_files() {
    let t = normal();
    let path = t.record("да", "ru");
    fs::set_permissions(&path, fs::Permissions::from_mode(0o622)).unwrap();
    unverified(&t);
    fs::set_permissions(&path, fs::Permissions::from_mode(0o600)).unwrap();
    let other = path.with_file_name("copy");
    fs::rename(&path, &other).unwrap();
    symlink(other, path).unwrap();
    unverified(&t);
}
#[test]
fn test_wrong_session_and_missing_hook() {
    let mut t = start("codex", json!({}));
    t.record("да", "ru");
    t.sid = "other".into();
    deny(&t, "no_bound_chat_decision");
    t.sid = "primary".into();
    fs::remove_file(&t.hooks).unwrap();
    deny(&t, "no_bound_chat_decision");
}
#[test]
fn test_terminal_only() {
    let t = start("claude", json!({"terminal_only":true}));
    t.record("да", "");
    deny(&t, "no_bound_chat_decision");
}
#[test]
fn test_changed_files() {
    let t = normal();
    t.record("да", "ru");
    fs::write(t.s.wt.join("product"), "changed").unwrap();
    deny(&t, "outside_scope:product");
}
#[test]
fn test_previous_revision() {
    let mut t = normal();
    let (old, binding) = code(&t, true);
    t.view["chat_binding"] = json!(binding);
    t.record("да", "ru");
    unverified(&t);
    t.record(&format!("no {old}"), "");
    deny(&t, "stale_chat_decision");
}
fn hook(t: &Gate, prompt: &str, extra: Value) -> Value {
    let mut payload = json!({"prompt":prompt,"session_id":t.sid,"cwd":t.s.main,"hook_event_name":"UserPromptSubmit"});
    payload
        .as_object_mut()
        .unwrap()
        .extend(extra.as_object().unwrap().clone());
    let mut cmd = command(t);
    cmd.current_dir(&t.s.root)
        .env_remove("DELIVER_SESSION_ID")
        .env_remove("CODEX_THREAD_ID")
        .env("TEST_HOST", t.host);
    replay(cmd, "chat::hook::replay", "HOOK ", payload)
}
fn context(out: &Value) -> &str {
    assert_eq!(
        out["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit",
        "{out}"
    );
    out["hookSpecificOutput"]["additionalContext"]
        .as_str()
        .unwrap()
}
fn denied(t: &Gate, prompt: &str, silent: bool, extra: Value) {
    let before = t.raw();
    let out = hook(t, prompt, extra);
    if silent {
        assert!(out.is_null(), "{out}");
    } else {
        assert_eq!(out, expected::hook(expected::RETRY));
    }
    assert_eq!(t.raw(), before);
}
fn retry(t: &Gate) {
    denied(t, "да", false, json!({}));
}
fn submit(t: &Gate, kind: &str, prompt: &str) -> (Value, Value) {
    let before = state(t);
    let out = hook(t, prompt, json!({"attachments":[]}));
    assert!(context(&out).contains(&format!("recorded {kind}")), "{out}");
    denied(t, prompt, true, json!({}));
    let after = accepted(t, kind);
    expected::verified(t, &before, &after, kind);
    let note=format!("Deliver: recorded {kind} for gate_b. Read deliver-engine next. No publication was requested.");
    assert_eq!(
        out,
        expected::hook(if before["config"]["auto_publish"] == true {
            expected::SHIP
        } else {
            &note
        })
    );
    (out, after)
}
// The same prompt matrix runs independently against both transcript formats.
mod claude {
    const HOST: &str = "claude";
    include!("hooks.rs");
}
mod codex {
    const HOST: &str = "codex";
    include!("hooks.rs");
}

#[test]
fn codex_records_after_prompt_hook_returns() {
    for (prompt, kind) in [("да", "approve"), ("нет", "reject")] {
        let t = start("codex", json!({}));
        let before = t.raw();
        let out = hook(&t, prompt, json!({"turn_id":"turn-1"}));
        assert_eq!(t.raw(), before);
        assert!(context(&out).contains("pending"), "{out}");
        // Codex waits for the hook's pipes to close before appending the user turn.
        std::thread::sleep(std::time::Duration::from_millis(100));
        t.record(prompt, "ru");
        for _ in 0..100 {
            if t.raw() != before {
                break;
            }
            std::thread::sleep(std::time::Duration::from_millis(50));
        }
        accepted(&t, kind);
    }
}

#[test]
fn codex_pending_hook_rejects_another_turn_or_decision() {
    let t = start("codex", json!({}));
    let before = t.raw();
    let mut processes = Vec::new();
    for (turn, kind) in [("turn-2", "approve"), ("turn-1", "reject")] {
        let mut cmd = command(&t);
        let mut input = bounded::capture();
        let request = json!({"state":digest(&state(&t)),"turn":turn,"kind":kind,"code":null});
        write!(input, "{request}").unwrap();
        input.rewind().unwrap();
        cmd.stdin(input);
        cmd.env("TEST_CODEX_FOLLOWUP", "1");
        processes.push(cmd);
    }
    t.record("да", "ru");
    for mut cmd in processes {
        let output = bounded::output(cmd.args(["--ignored", "--exact", "chat::hook::replay"]), 12);
        assert!(output.status.success(), "{output:?}");
        assert_eq!(t.raw(), before);
    }
}
