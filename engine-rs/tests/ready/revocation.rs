use super::*;

const REVOKE: &[&str] = &["ready", "revoke"];

#[test]
fn revoke_without_a_grant_still_cancels_the_initial_prompt() {
    let f = Fixture::new();
    let display = f.prompt(true, false, || {
        assert!(denied(&mut f.engine(REVOKE)).contains("no_active_grant_for_origin"));
    });
    assert!(
        display.contains("grant_changed_during_authorization"),
        "{display}"
    );
    assert!(denied(&mut f.engine(CLAIM)).contains("authorization_required"));
}

#[test]
fn changed_origin_cannot_report_successful_revocation() {
    let f = Fixture::authorized();
    let a = run(&mut f.engine(CLAIM));
    let wt = checkout(&f, &a);
    f.git(&[
        "remote",
        "set-url",
        "origin",
        "https://github.com/example/other.git",
    ]);
    assert!(denied(&mut f.engine(REVOKE)).contains("no_active_grant_for_origin"));
    f.git(&[
        "remote",
        "set-url",
        "origin",
        "https://github.com/example/widgets.git",
    ]);
    let revoked = run(&mut f.engine(REVOKE));
    assert_eq!(revoked["status"], "revoked");
    assert_eq!(revoked["repository"], "example/widgets");
    denied(
        f.engine(&[
            "init",
            "--claim",
            a["claim_id"].as_str().unwrap(),
            "--host",
            "test",
        ])
        .current_dir(wt),
    );
}

#[test]
fn base_drift_blocks_locally_without_posting_a_label() {
    let f = Fixture::authorized();
    let a = run(&mut f.engine(CLAIM));
    let id = a["claim_id"].as_str().unwrap();
    let wt = checkout(&f, &a);
    f.git(&["commit", "--allow-empty", "-m", "next"]);
    f.git(&["push", "origin", "main"]);
    let error = denied(
        f.engine(&["init", "--claim", id, "--host", "test"])
            .current_dir(wt),
    );
    assert!(error.contains("grant_binding_changed"), "{error}");
    let status = run(&mut f.engine(&["ready", "resume", "--claim", id]));
    assert_eq!(status["status"], "needs-human");
    assert_eq!(status["sync"], "unauthorized");
    let trace = fs::read_to_string(f.0.join("trace")).unwrap();
    assert!(!trace.contains("-X POST"), "{trace}");
}

fn rearm(f: &Fixture) {
    let mut issue = f.issue(2, "maintainer");
    let mut events: Value =
        serde_json::from_slice(&fs::read(f.0.join("events2")).unwrap()).unwrap();
    let stamp = chrono::DateTime::<chrono::Utc>::from(std::time::SystemTime::now())
        + chrono::Duration::seconds(1);
    let at = stamp.to_rfc3339_opts(chrono::SecondsFormat::Secs, true);
    for (id, event, when) in [
        (3, "unlabeled", "2025-01-04T00:00:00Z"),
        (4, "labeled", &at),
    ] {
        events.as_array_mut().unwrap().push(json!({"id":id,"event":event,"actor":{"login":"maintainer"},"created_at":when,"label":{"name":"agent-ready"}}));
    }
    issue["updated_at"] = json!(at);
    f.write("events2", events);
    f.write("issue2", issue.clone());
    f.write("issues", json!([issue]));
}

#[test]
fn revoked_flow_requires_intact_state_for_rearm() {
    let f = Fixture::authorized();
    start(&f);
    run(&mut f.engine(REVOKE));
    f.terminal(true);
    rearm(&f);
    let dir = fs::read_dir(f.0.join(".config/deliver/ready"))
        .unwrap()
        .next()
        .unwrap()
        .unwrap()
        .path();
    let path = fs::read_dir(dir)
        .unwrap()
        .map(|e| e.unwrap().path())
        .find(|p| {
            p.file_name()
                .unwrap()
                .to_string_lossy()
                .starts_with("flow-")
        })
        .unwrap();
    let content = fs::read(&path).unwrap();
    fs::write(&path, "damaged").unwrap();
    assert_eq!(run(&mut f.engine(CLAIM))["status"], "empty");
    fs::remove_file(&path).unwrap();
    assert_eq!(run(&mut f.engine(CLAIM))["status"], "empty");
    fs::write(&path, content).unwrap();
    assert_eq!(run(&mut f.engine(CLAIM))["number"], 2);
}

#[test]
fn revoke_after_crash_requires_history_even_if_branches_disappear() {
    let f = Fixture::authorized();
    let (wt, s) = reviewed(&f);
    let next = run(&mut action(&f, &wt, &s, &["ready", "decide"], "decision"));
    let branch = success(
        f.cmd("git")
            .current_dir(&wt)
            .args(["branch", "--show-current"])
            .output()
            .unwrap(),
    );
    // Pause on the first observation after creation, before ship can acknowledge the PR.
    let gh = f.0.join("bin/gh");
    let script = fs::read_to_string(&gh).unwrap();
    fs::write(&gh, script.replacen("case \"$*\" in",r#"case "$*" in
   "pr list --repo github.com/example/widgets "*"--state all"*) touch "$HOME/history"; echo '[{"state":"MERGED","url":"https://github.com/example/widgets/pull/9","isCrossRepository":false}]'; exit;;
   "pr list"*) if [ -f "$HOME/pr" ]; then touch "$HOME/wait"; /bin/sleep 1; fi;;
esac
case "$*" in"#,1)).unwrap();
    let mut child = action(&f, &wt, &next, &["ship"], "")
        .args(["--polls", "1"])
        .spawn()
        .unwrap();
    let start = Instant::now();
    while !f.0.join("wait").exists() {
        assert_eq!(child.try_wait().unwrap(), None);
        if start.elapsed() > Duration::from_secs(60) {
            let _ = child.kill();
            let _ = child.wait();
            panic!("PR creation timeout");
        }
        std::thread::sleep(Duration::from_millis(10));
    }
    child.kill().unwrap();
    child.wait().unwrap();
    run(&mut f.engine(REVOKE));
    f.git(&["worktree", "remove", "--force", wt.to_str().unwrap()]);
    f.git(&["branch", "-D", &branch]);
    f.git(&["push", "origin", &format!(":refs/heads/{branch}")]);
    f.terminal(true);
    rearm(&f);
    let result = run(f.engine(CLAIM).env("GH_HOST", "other.invalid"));
    assert_eq!(result["status"], "empty", "{result}");
    assert!(f.0.join("history").exists());
}
