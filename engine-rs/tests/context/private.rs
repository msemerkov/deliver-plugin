use super::*;
use std::{
    os::unix::{fs::symlink, io::AsRawFd},
    process::Stdio,
    thread,
    time::{Duration, Instant},
};

fn setup() -> (Sandbox, Value) {
    let s = Sandbox::new();
    let state = fixture(&s, "state");
    assert_eq!(state["diff_base"], s.git(&["rev-parse", "HEAD"]));
    fs::write(s.data.join("profile.md"), "private profile content").unwrap();
    fs::write(s.data.join("plan.md"), "only this flow").unwrap();
    persist(&s, &state);
    (s, state)
}
#[test]
fn four() {
    let (s, _) = setup();
    let rows = tape(&s, "four", 4);
    for i in 0..4 {
        replay(&s, &rows, i)
    }
}
#[test]
fn handoff() {
    let (s, _) = setup();
    let rows = tape(&s, "handoff", 7);
    let path = s.data.join("state.json");
    let before = fs::read(&path).unwrap();
    for i in 0..6 {
        replay(&s, &rows, i)
    }
    fs::write(s.wt.join("product"), "pending").unwrap();
    replay(&s, &rows, 6);
    assert_eq!(fs::read(path).unwrap(), before);
}
#[test]
fn read() {
    let (s, _) = setup();
    fs::write(s.wt.join("файл"), "привет 😀\n\t").unwrap();
    let rows = tape(&s, "read", 7);
    for i in 0..7 {
        replay(&s, &rows, i)
    }
}
#[test]
fn private() {
    let (s, _) = setup();
    symlink("product", s.wt.join("link")).unwrap();
    fs::write(s.wt.join("binary"), b"x\0y").unwrap();
    fs::write(s.wt.join("large"), vec![b'a'; 512 * 1024 + 1]).unwrap();
    fs::write(s.wt.join(".env.local"), "private").unwrap();
    fs::hard_link(s.wt.join("product"), s.wt.join("copy")).unwrap();
    let rows = tape(&s, "private", 10);
    for i in 0..10 {
        replay(&s, &rows, i)
    }
    assert!(saved(&s).is_empty());
}
fn review(s: &Sandbox, mut state: Value, revision: usize) {
    state["step"] = json!("review");
    state["revision"] = json!(revision);
    state["journal"]
        .as_array_mut()
        .unwrap()
        .extend_from_slice(&fixture(s, "review").as_array().unwrap()[..revision]);
    if revision == 3 {
        state["cycles"]["code_review"] = json!(1)
    }
    persist(s, &state)
}
#[test]
fn prior_report() {
    let (s, state) = setup();
    review(&s, state, 3);
    let rows = tape(&s, "prior_report", 2);
    replay(&s, &rows, 0);
    let reports = s.data.join("reports");
    fs::create_dir(&reports).unwrap();
    fs::write(
        reports.join("demo-1-deliver-correctness-reviewer.json"),
        "{}",
    )
    .unwrap();
    fs::write(s.data.join("diff-snapshot-1.patch"), "").unwrap();
    replay(&s, &rows, 1);
}
#[test]
fn literal_and_isolation() {
    let (s, mut state) = setup();
    fs::write(s.wt.join("--compact"), "literal").unwrap();
    let rows = tape(&s, "literal_and_isolation", 7);
    replay(&s, &rows, 0);
    for (i, key) in [(1, "session_id"), (4, "flow_id")] {
        replay(&s, &rows, i);
        state[key] = json!("changed");
        persist(&s, &state);
        replay(&s, &rows, i + 1);
        replay(&s, &rows, i + 2);
    }
}
#[test]
fn exclusive_lock() {
    let (s, _) = setup();
    let lock = fs::File::create(s.data.join("engine.lock")).unwrap();
    // SAFETY: lock owns this open descriptor through the call.
    assert_eq!(unsafe { libc::flock(lock.as_raw_fd(), libc::LOCK_EX) }, 0);
    let mut child = s
        .command(&["handoff"])
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    thread::sleep(Duration::from_millis(250));
    let waiting = child.try_wait().unwrap().is_none();
    let empty = !s.data.join("handoffs").exists();
    drop(lock);
    let start = Instant::now();
    while child.try_wait().unwrap().is_none() {
        if start.elapsed() > Duration::from_secs(10) {
            let _ = child.kill();
            child.wait().unwrap();
            panic!("handoff did not resume")
        }
        thread::sleep(Duration::from_millis(10));
    }
    assert!(waiting && empty);
    let result = parse(child.wait_with_output().unwrap(), 0);
    let mut rows = tape(&s, "exclusive_lock", 1);
    estimate(&mut rows[0]["reply"]);
    assert_eq!(result, rows[0]["reply"]);
    replay(&s, &rows, 0);
}
#[test]
fn analysis() {
    let (s, mut st) = setup();
    let policy = s.wt.join(".github/deliver.json");
    fs::create_dir_all(s.wt.join(".github/workflows")).unwrap();
    fs::write(
        &policy,
        r#"{"label_rules": {"docs": ["docs/**"]}, "required_checks": ["lint"]}"#,
    )
    .unwrap();
    fs::write(
        s.wt.join(".github/workflows/ci.yml"),
        "jobs:\n  test:\n    steps:\n      - run: make test\n      - run: touch dangerous\n",
    )
    .unwrap();
    s.git(&["add", ".github"]);
    s.git(&["commit", "-m", "base policy"]);
    st["diff_base"] = json!(s.git(&["rev-parse", "HEAD"]));
    persist(&s, &st);
    fs::write(policy, "{}").unwrap();
    fs::create_dir(s.wt.join("docs")).unwrap();
    fs::write(s.wt.join("docs/help.md"), "").unwrap();
    let rows = tape(&s, "analysis", 2);
    replay(&s, &rows, 0);
    st["mode"] = json!("shadow");
    persist(&s, &st);
    replay(&s, &rows, 1);
    assert!(!s.wt.join("dangerous").exists());
}
#[test]
fn failed_batch_and_cache() {
    let (s, _) = setup();
    fs::write(s.wt.join("bad"), b"\xff").unwrap();
    let rows = tape(&s, "failed_batch_and_cache", 4);
    replay(&s, &rows, 0);
    replay(&s, &rows, 1);
    let path = s
        .data
        .join("handoffs")
        .join(saved(&s).keys().next().unwrap());
    fs::write(&path, "[]").unwrap();
    replay(&s, &rows, 2);
    fs::remove_file(&path).unwrap();
    symlink(s.wt.join("product"), &path).unwrap();
    replay(&s, &rows, 3);
    assert_eq!(fs::read(s.wt.join("product")).unwrap(), b"initial");
}
#[test]
fn binding_and_scope() {
    let (s, mut st) = setup();
    let rows = tape(&s, "binding_and_scope", 3);
    st["config"]["tests"] = json!(["product"]);
    persist(&s, &st);
    replay(&s, &rows, 0);
    st["flow_id"] = json!("a".repeat(129));
    persist(&s, &st);
    replay(&s, &rows, 1);
    replay(&s, &rows, 2);
}
#[test]
fn isolated_pointer_and_budget() {
    let (s, st) = setup();
    let before = snapshot::inventory(&s.main);
    let result = invoke(
        &s,
        &[
            "handoff",
            "--role",
            "implementer",
            "--budget",
            "10",
            "--used",
            "11",
        ],
        0,
    );
    assert_eq!(result["fork_turns"], "none");
    assert_eq!(result["scope_paths"], json!([s.wt.join("product")]));
    assert_eq!(result["tests_readonly"], true);
    assert_eq!(result["warnings"], json!(["context_budget_exceeded"]));
    assert_eq!(result["pointer"]["worktree"], json!(s.wt));
    let file = s.data.join("handoffs/demo-0-implementer.json");
    assert_eq!(result["pointer"]["handoff_path"], json!(file));
    let data = fs::read_to_string(file).unwrap();
    assert_eq!(serde_json::from_str::<Value>(&data).unwrap(), result);
    assert_eq!(saved(&s).len(), 1);
    for key in [
        "private profile content",
        "hidden-argument",
        "only this flow",
        "session_id",
    ] {
        assert!(!data.contains(key))
    }
    assert_eq!(
        fs::read(s.data.join("state.json")).unwrap(),
        state_bytes(&st)
    );
    assert_eq!(snapshot::inventory(&s.main), before);
}
fn reject(s: &Sandbox, args: &[&str], reason: &str) {
    let view = invoke(s, args, 1);
    assert_eq!(view["accepted"], false);
    assert_eq!(
        view["reason"].as_str().unwrap().split(':').next().unwrap(),
        reason
    )
}
#[test]
fn roles_and_stale_revision() {
    let (s, st) = setup();
    reject(
        &s,
        &["handoff", "--role", "tester"],
        "role_not_allowed_at_step",
    );
    review(&s, st, 1);
    // The CLI always reloads under lock. It cannot accept a stale in-memory state.
    reject(
        &s,
        &["handoff", "--role", "implementer"],
        "role_not_allowed_at_step",
    );
    let result = invoke(
        &s,
        &["handoff", "--role", "deliver-correctness-reviewer"],
        0,
    );
    assert_eq!(result["review_scope"], "combined");
    assert_eq!(result["report_fields"]["revision"], 1);
    assert_eq!(
        result["report_path"],
        json!(s
            .data
            .join("reports/demo-1-deliver-correctness-reviewer.json"))
    );
    fs::write(s.wt.join("product"), "drift").unwrap();
    reject(
        &s,
        &["handoff", "--role", "correctness-reviewer"],
        "outside_scope",
    );
}
#[test]
fn read_cache_isolation() {
    let (s, mut st) = setup();
    let read = |consumer: &str| {
        invoke(&s, &["read", "--consumer", consumer, "product"], 0)["files"][0].clone()
    };
    assert_eq!(read("worker1")["text"], "initial");
    assert!(read("worker1").get("text").is_none());
    assert_eq!(read("worker2")["text"], "initial");
    assert_eq!(
        invoke(
            &s,
            &["read", "--consumer", "worker1", "--refresh", "product"],
            0
        )["files"][0]["text"],
        "initial"
    );
    fs::write(s.wt.join("product"), "new").unwrap();
    assert_eq!(read("worker1")["text"], "new");
    for (key, value) in [("session_id", "fresh-session"), ("flow_id", "fresh-flow")] {
        st[key] = json!(value);
        persist(&s, &st);
        assert_eq!(read("worker1")["text"], "new");
    }
    reject(&s, &["handoff", "--role", "implementer"], "outside_scope");
}
#[test]
fn reject_unsafe_paths() {
    let (s, _) = setup();
    symlink(s.main.join("product"), s.wt.join("link")).unwrap();
    fs::write(s.wt.join(".env.local"), "secret").unwrap();
    for path in [
        ".agents/deliver/state.json",
        ".git",
        "../outside",
        "link",
        ".env.local",
        s.wt.join("product").to_str().unwrap(),
    ] {
        assert_eq!(
            invoke(&s, &["read", "--consumer", "test", path], 1)["accepted"],
            false
        )
    }
    reject(
        &s,
        &["read", "--consumer", "", "product"],
        "invalid_context_request",
    );
    reject(&s, &["handoff", "--budget", "0"], "invalid_context_budget");
    assert!(saved(&s).is_empty());
}
