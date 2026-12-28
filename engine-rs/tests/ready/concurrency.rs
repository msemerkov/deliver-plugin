use super::*;

#[test]
fn revoke_during_authorization_cancels_pending_prompt() {
    let f = Fixture::authorized();
    let display = f.prompt(true, false, || {
        let mut revoke = f
            .engine(&["ready", "revoke"])
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        let start = Instant::now();
        while revoke.try_wait().unwrap().is_none() {
            if start.elapsed() > Duration::from_secs(5) {
                let _ = revoke.kill();
                let _ = revoke.wait();
                panic!("revoke blocked by authorization prompt");
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        assert!(success(revoke.wait_with_output().unwrap()).contains("revoked"));
    });
    assert!(
        display.contains("grant_changed_during_authorization"),
        "{display}"
    );
    assert!(denied(&mut f.engine(CLAIM)).contains("authorization_required"));
}

#[test]
fn revoke_between_build_and_test() {
    let f = Fixture::new();
    let mut p = policy();
    let c = &mut p["templates"]["patch"]["config"];
    c["build"] = json!([
        "sh",
        "-c",
        r#"touch "$HOME/start"; for i in 1 2 3 4 5 6 7 8 9 10; do test -f "$HOME/resume" && exit 0; /bin/sleep 1; done; exit 1"#
    ]);
    c["test"] = json!(["sh", "-c", r#"touch "$HOME/late""#]);
    f.write("policy.json", p);
    f.terminal(true);
    let (wt, mut s) = start(&f);
    for (step, dir) in [("implement", "src"), ("tests", "tests")] {
        fs::create_dir(wt.join(dir)).unwrap();
        fs::write(wt.join(dir).join("widget"), "new\n").unwrap();
        s = run(&mut action(&f, &wt, &s, &["event", step], step));
    }
    let child = action(&f, &wt, &s, &["event", "green"], "green")
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let start = Instant::now();
    while !f.0.join("start").exists() {
        assert!(start.elapsed() < Duration::from_secs(10));
        std::thread::sleep(Duration::from_millis(20));
    }
    assert_eq!(
        run(&mut f.engine(&["ready", "revoke"]))["status"],
        "revoked"
    );
    fs::write(f.0.join("resume"), "").unwrap();
    let out = child.wait_with_output().unwrap();
    assert!(!out.status.success());
    assert!(
        String::from_utf8_lossy(&out.stderr).contains("revoked_claim"),
        "{out:?}"
    );
    assert!(!f.0.join("late").exists());
}
