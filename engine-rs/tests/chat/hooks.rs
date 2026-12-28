use super::*;
fn gate(options: Value) -> Gate {
    start(HOST, options)
}
#[test]
fn test_auto_and_duplicate() {
    let t = gate(json!({"auto_publish":true,"message":"demo"}));
    t.record("да", "ru");
    let (out, s) = submit(&t, "approve", "да");
    assert!(context(&out).contains("deliver-engine ship"));
    assert_eq!(s["step"], "publish");
    assert_eq!(t.s.git(&["rev-list", "--count", "main..HEAD"]), "0");
}
#[test]
fn test_reject_and_duplicate() {
    let t = gate(json!({}));
    t.record("NO", "en");
    assert_eq!(submit(&t, "reject", "NO").1["step"], "implement");
}
#[test]
fn test_stale_code_and_revision() {
    let mut t = gate(json!({}));
    let (current, binding) = code(&t, false);
    assert_eq!(t.view["chat_binding"], binding);
    let (old, binding) = code(&t, true);
    t.view["chat_binding"] = json!(binding);
    t.record("да", "ru");
    retry(&t);
    let stale = format!("approve {old}");
    t.record(&stale, "");
    denied(&t, &stale, true, json!({}));
    denied(&t, &format!("approve {current}"), false, json!({}));
    let prompt = format!("approve {}", current.to_lowercase());
    t.record(&prompt, "");
    retry(&t);
    submit(&t, "approve", &prompt);
}
#[test]
fn test_superseded_or_unflushed() {
    let t = gate(json!({}));
    retry(&t);
    t.record("да", "");
    retry(&t);
    t.record("да", "ru");
    t.record("нет", "ru");
    retry(&t);
    t.record("отмена", "");
    denied(&t, "нет", false, json!({}));
}
#[test]
fn test_stale_files() {
    let t = gate(json!({}));
    t.record("да", "ru");
    fs::write(t.s.wt.join("product"), "new edit").unwrap();
    retry(&t);
}
#[test]
fn test_ignored_payloads() {
    let t = gate(json!({}));
    t.record("да", "ru");
    for extra in [
        json!({"session_id":"other"}),
        json!({"cwd":"."}),
        json!({"cwd":t.s.root}),
        json!({"agent_id":"a"}),
        json!({"attachments":["file"]}),
        json!({"hook_event_name":"Stop"}),
        json!({"prompt":"да, опубликуй"}),
    ] {
        denied(&t, "да", true, extra);
    }
}
#[test]
fn test_ambiguous_worktrees() {
    let t = gate(json!({}));
    t.record("да", "ru");
    let other = t.s.root.join("second");
    t.s.git(&[
        "worktree",
        "add",
        "-b",
        "feature/other",
        other.to_str().unwrap(),
    ]);
    let copy = other.join(".agents/deliver/state.json");
    fs::create_dir_all(copy.parent().unwrap()).unwrap();
    fs::write(copy, t.raw()).unwrap();
    denied(&t, "да", true, json!({}));
}
#[test]
fn test_late_flush_then_sync() {
    let t = gate(json!({}));
    retry(&t);
    t.record("да", "ru");
    assert_eq!(invoke(&t, &["sync-chat"])["step"], "publish");
    denied(&t, "да", true, json!({}));
    accepted(&t, "approve");
}
#[test]
fn test_session_rebound() {
    let mut t = gate(json!({}));
    t.record("да", "ru");
    t.sid = "new".into();
    let view = invoke(&t, &["resume"]);
    assert!(view["chat_binding"].is_string());
    assert_ne!(view["chat_binding"], t.view["chat_binding"]);
    t.sid = "primary".into();
    denied(&t, "да", true, json!({}));
    t.sid = "new".into();
    t.record("да", "ru");
    retry(&t);
}
#[test]
fn test_receipt_already_in_journal() {
    let t = gate(json!({}));
    let path = t.record("да", "ru");
    let text = fs::read_to_string(path).unwrap();
    let row: Value = serde_json::from_str(text.lines().last().unwrap()).unwrap();
    let mut s = state(&t);
    let receipt = digest(&json!([t.host, t.sid, row["timestamp"], "да"]));
    s["journal"].as_array_mut().unwrap().last_mut().unwrap()["evidence"]["receipt"] =
        json!(receipt);
    s["checksum"] = json!(digest(&s));
    fs::write(&t.path, s.to_string()).unwrap();
    retry(&t);
}
#[test]
fn test_terminal_only() {
    let t = gate(json!({"terminal_only":true}));
    t.record("да", "");
    denied(&t, "да", true, json!({}));
}
#[test]
fn test_competing_hooks() {
    let t = gate(json!({}));
    t.record("да", "ru");
    let replies = std::thread::scope(|scope| {
        let jobs: Vec<_> = (0..3)
            .map(|_| scope.spawn(|| hook(&t, "да", json!({}))))
            .collect();
        jobs.into_iter()
            .map(|j| j.join().unwrap())
            .filter(|v| !v.is_null())
            .collect::<Vec<_>>()
    });
    assert_eq!(replies.len(), 1, "{replies:?}");
    assert!(context(&replies[0]).contains("recorded approve"));
    let s = accepted(&t, "approve");
    assert_eq!(s["step"], "publish");
    assert_eq!(
        s["journal"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|r| r["source"] == "chat_hook")
            .count(),
        1
    );
}
