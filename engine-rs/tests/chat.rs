//! Exercise the real OS account boundary. Positive replays only run under cfg(test).
#![cfg(not(feature = "legacy-compat"))]
mod common;
use common::Sandbox;
#[path = "common/bounded.rs"]
mod bounded;
#[path = "chat/shared.rs"]
mod shared;
use serde_json::{json, Value};
use shared::Gate;
use std::{
    fs,
    io::{Read, Seek, Write},
    path::PathBuf,
    process::Command,
};

fn binary() -> PathBuf {
    fs::canonicalize(env!("CARGO_BIN_EXE_deliver-engine")).unwrap()
}
fn command(t: &Gate, args: &[&str]) -> Command {
    let mut cmd = t.s.command(args);
    if t.host == "codex" {
        cmd.env_remove("DELIVER_SESSION_ID")
            .env("CODEX_THREAD_ID", &t.sid);
    } else {
        cmd.env("DELIVER_SESSION_ID", &t.sid);
    }
    cmd
}
fn invoke(t: &Gate, args: &[&str]) -> Value {
    let out = bounded::output(&mut command(t, args), 25);
    assert!(out.status.success() && out.stderr.is_empty(), "{out:?}");
    serde_json::from_slice(&out.stdout).unwrap()
}
fn gate(host: &'static str) -> Gate {
    let mut random = [0u8; 16];
    fs::File::open("/dev/urandom")
        .unwrap()
        .read_exact(&mut random)
        .unwrap();
    let t = Gate::start(
        host,
        format!("{:032x}", u128::from_be_bytes(random)),
        json!({}),
    );
    assert_eq!(t.s.git(&["rev-list", "--count", "main..HEAD"]), "0");
    t
}
#[test]
fn chat_real_binary_ignores_fake_home() {
    let t = gate("claude");
    t.record("да", "ru");
    let before = t.raw();
    for args in [&["sync-chat"][..], &["--shadow", "sync-chat"]] {
        let out = bounded::output(&mut command(&t, args), 15);
        assert_eq!(out.status.code(), Some(1), "{out:?}");
        assert_eq!(
            serde_json::from_slice::<Value>(&out.stderr).unwrap(),
            json!({"accepted":false,"reason":
            if args[0] == "--shadow" {
                "shadow_chat_forbidden"
            } else {
                "host_message_not_verified"
            }})
        );
        assert_eq!(t.raw(), before);
    }
}
fn fake_transcript(host: &'static str) {
    let t = gate(host);
    let fake = t.record("да", "ru");
    let before = t.raw();
    for prompt in ["да", "hello"] {
        let mut file = bounded::capture();
        write!(file,"{}",json!({"prompt":prompt,"session_id":t.sid,"cwd":t.s.main,"hook_event_name":"UserPromptSubmit","transcript_path":fake})).unwrap();
        file.rewind().unwrap();
        let p = bounded::output(
            t.s.command(&["chat-gate", host])
                .env_remove("DELIVER_SESSION_ID")
                .current_dir(&t.s.root)
                .stdin(file),
            15,
        );
        assert!(p.status.success() && p.stderr.is_empty(), "{p:?}");
        if prompt == "да" {
            assert!(
                serde_json::from_slice::<Value>(&p.stdout).unwrap()["hookSpecificOutput"]
                    ["additionalContext"]
                    .as_str()
                    .unwrap()
                    .contains("sync-chat")
            );
        } else {
            assert!(p.stdout.is_empty());
        }
        assert_eq!(t.raw(), before);
    }
}
#[test]
fn claude_ignores_fake_transcript() {
    fake_transcript("claude");
}
#[test]
fn codex_ignores_fake_transcript() {
    fake_transcript("codex");
}
#[test]
fn codex_mixed_registration() {
    let t = gate("codex");
    t.register(&binary(), true);
    assert!(invoke(&t, &["next"]).get("chat_binding").is_none());
}
#[test]
fn codex_native_registration() {
    let t = gate("codex");
    t.register(&binary(), false);
    let next = invoke(&t, &["next"]);
    assert!(next["chat_binding"].is_string());
    assert_eq!(next["chat_binding"], t.view["chat_binding"]);
    t.register(&t.s.root.join("other"), false);
    assert!(invoke(&t, &["next"]).get("chat_binding").is_none());
}
#[test]
fn chat_active_mode_preserves_settings() {
    let t = gate("claude");
    let before = t.raw();
    let config = t.s.data.join("config.json");
    let saved = fs::read(&config).unwrap();
    assert_eq!(invoke(&t, &["mode"]), json!({"mode":"enforce"}));
    assert_eq!(t.raw(), before);
    assert_eq!(fs::read(config).unwrap(), saved);
}
