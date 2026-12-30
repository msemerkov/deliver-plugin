use super::*;

fn rolling() -> Fixture {
    let f = Fixture::new();
    let mut p = policy();
    p["base_mode"] = json!("rolling");
    p["max_parallel_tasks"] = json!(2);
    f.write("policy.json", p);
    f.terminal(true);
    f
}

fn advance(f: &Fixture, name: &str) -> String {
    let path = f.0.join("repo").join(name);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(path, "change").unwrap();
    f.git(&["add", name]);
    f.git(&["commit", "-m", "next"]);
    f.git(&["push", "origin", "main"]);
    f.git(&["rev-parse", "HEAD"])
}

#[test]
fn each_claim_keeps_its_own_base() {
    let f = rolling();
    let first = run(&mut f.engine(CLAIM));
    let sha = advance(&f, "src/other");
    let second = run(&mut f.engine(CLAIM));
    assert_eq!(second["base_sha"], sha);
    assert_eq!(first["generation"], second["generation"]);
    assert_eq!(first["policy_digest"], second["policy_digest"]);
    advance(&f, "tests/other");
    for a in [first, second] {
        let wt = checkout(&f, &a);
        let id = a["claim_id"].as_str().unwrap();
        let s = run(f
            .engine(&["init", "--claim", id, "--host", "test"])
            .current_dir(&wt));
        assert_eq!(s["step"], "implement");
        let dir = fs::read_dir(f.0.join(".config/deliver/ready"))
            .unwrap()
            .next()
            .unwrap()
            .unwrap()
            .path();
        let flow: Value =
            serde_json::from_slice(&fs::read(dir.join(format!("flow-{id}.json"))).unwrap())
                .unwrap();
        assert_eq!(flow["diff_base"], a["base_sha"]);
    }
}

#[test]
fn rejects_rollback_even_to_authorized_commit() {
    let f = rolling();
    advance(&f, "src/other");
    run(&mut f.engine(CLAIM));
    f.git(&["push", "origin", "+HEAD~1:refs/heads/main"]);
    assert!(denied(&mut f.engine(CLAIM)).contains("rolling_history_changed"));
}

#[test]
fn rejects_protected_changes() {
    for name in [
        ".github/workflows/test.yml",
        "Makefile",
        "src/private/item",
        "src/auth.rs",
        "src/package.json",
    ] {
        let f = rolling();
        advance(&f, name);
        assert!(
            denied(&mut f.engine(CLAIM)).contains("rolling_policy_changed"),
            "{name}"
        );
    }
}

#[test]
fn fetches_remote_tip_without_moving_local_branch() {
    let f = rolling();
    let before = f.git(&["rev-parse", "HEAD"]);
    let tree = f.git(&["rev-parse", "HEAD^{tree}"]);
    let sha = f.git(&[
        "--git-dir=../bare",
        "-c",
        "user.name=Remote",
        "-c",
        "user.email=remote@example.org",
        "commit-tree",
        &tree,
        "-p",
        &before,
        "-m",
        "external merge",
    ]);
    f.git(&["--git-dir=../bare", "update-ref", "refs/heads/main", &sha]);
    assert!(denied(&mut f.engine(CLAIM)).contains("fetch failed"));
    f.write("allow-fetch", json!(true));
    let a = run(&mut f.engine(CLAIM));
    assert_eq!(a["base_sha"], sha);
    assert_eq!(f.git(&["rev-parse", "HEAD"]), before);
    assert_eq!(f.git(&["rev-parse", "origin/main"]), before);
}

#[test]
fn invalid_mode_is_never_implicit_consent() {
    let f = Fixture::new();
    for mode in [json!("auto"), Value::Null, json!(true)] {
        let mut p = policy();
        p["base_mode"] = mode;
        f.write("policy.json", p);
        assert!(denied(&mut f.engine(POLICY)).contains("invalid_base_mode"));
    }
}

#[test]
fn merge_after_review_preserves_publication_evidence() {
    let f = rolling();
    let (wt, s) = reviewed(&f);
    // A GitHub merge changes only the remote. Preserve the coordinator's
    // main checkout guard throughout the active assignment.
    let before = f.git(&["rev-parse", "HEAD"]);
    f.git(&["clone", "-b", "main", "../bare", "../other"]);
    let remote = |args: &[&str]| f.git(&[&["-C", "../other"][..], args].concat());
    remote(&["config", "user.name", "Other"]);
    remote(&["config", "user.email", "other@example.org"]);
    remote(&["switch", "-c", "another"]);
    fs::create_dir(f.0.join("other/src")).unwrap();
    fs::write(f.0.join("other/src/other"), "other").unwrap();
    remote(&["add", "src/other"]);
    remote(&["commit", "-m", "other"]);
    remote(&["switch", "main"]);
    remote(&["merge", "--no-ff", "-m", "merge", "another"]);
    remote(&["push", "origin", "main"]);
    f.write("allow-fetch", json!(true));
    let next = run(&mut action(&f, &wt, &s, &["ready", "decide"], "decision"));
    let done = run(action(&f, &wt, &next, &["ship"], "").args(["--polls", "1"]));
    assert_eq!(done["step"], "done");
    assert!(!wt.join("src/other").exists());
    let a = run(&mut f.engine(CLAIM));
    assert_eq!(a["base_sha"], remote(&["rev-parse", "HEAD"]));
    assert_eq!(before, f.git(&["rev-parse", "HEAD"]));
}

#[test]
fn no_expiry_survives_merge_but_not_revocation() {
    let f = Fixture::new();
    let mut p = policy();
    p["base_mode"] = json!("rolling");
    p["expires_at"] = json!("never");
    f.write("policy.json", p);
    assert!(denied(&mut f.engine(POLICY)).contains("operator_terminal_required"));
    assert!(f.terminal(false).contains("No expiry"));
    assert!(denied(&mut f.engine(CLAIM)).contains("authorization_required"));
    assert!(f.terminal(true).contains("No expiry"));
    let head = advance(&f, "src/other");
    let a = run(&mut f.engine(CLAIM));
    assert_eq!(a["base_sha"], head);
    run(&mut f.engine(&["ready", "revoke"]));
    assert!(denied(&mut f.engine(CLAIM)).contains("authorization_required"));
}

#[test]
fn malformed_expiry_never_grants_access() {
    let f = Fixture::new();
    for expiry in [
        json!("Never"),
        json!("never "),
        json!(false),
        Value::Null,
        json!(""),
    ] {
        let mut p = policy();
        p["expires_at"] = expiry;
        f.write("policy.json", p);
        assert!(!denied(&mut f.engine(POLICY)).contains("operator_terminal_required"));
    }
    assert!(denied(&mut f.engine(CLAIM)).contains("authorization_required"));
}

const PREVIEW: &[&str] = &["ready", "accept-base"];
fn accept(f: &Fixture, p: &Value) -> Command {
    f.engine(&[
        "ready",
        "accept-base",
        "--from",
        p["from"].as_str().unwrap(),
        "--to",
        p["to"].as_str().unwrap(),
        "--review",
        p["review"].as_str().unwrap(),
    ])
}
fn queue(f: &Fixture) -> Value {
    let dir = fs::read_dir(f.0.join(".config/deliver/ready"))
        .unwrap()
        .next()
        .unwrap()
        .unwrap()
        .path();
    serde_json::from_slice(&fs::read(dir.join("queue.json")).unwrap()).unwrap()
}

#[test]
fn explicit_checkpoint_keeps_grant_and_write_scope() {
    let f = rolling();
    let before = queue(&f);
    let sha = advance(&f, "pyproject.toml");
    let p = run(&mut f.engine(PREVIEW));
    assert_eq!(p["to"], sha);
    assert_eq!(p["changes"][0]["path"], "pyproject.toml");
    assert_eq!(queue(&f), before);
    assert!(denied(&mut f.engine(CLAIM)).contains("rolling_policy_changed"));
    let mut bad = p.clone();
    bad["review"] = json!("invalid");
    assert!(denied(&mut accept(&f, &bad)).contains("stale_base_review"));
    assert_eq!(run(&mut accept(&f, &p))["status"], "accepted");
    let after = queue(&f);
    assert_eq!(before["grant"], after["grant"]);
    assert_eq!(before["claims"], after["claims"]);
    assert_eq!(after["rolling_head"], sha);
    assert_eq!(after["base_acceptances"][0]["review"], p["review"]);
    assert_eq!(run(&mut f.engine(PREVIEW))["status"], "current");
    assert_eq!(run(&mut f.engine(CLAIM))["base_sha"], sha);
}

#[test]
fn stale_and_active_base_reviews_are_refused() {
    let f = rolling();
    let base = queue(&f)["rolling_head"].clone();
    advance(&f, "uv.lock");
    let p = run(&mut f.engine(PREVIEW));
    advance(&f, "CLAUDE.md");
    assert!(denied(&mut accept(&f, &p)).contains("stale_base_review"));
    assert_eq!(queue(&f)["rolling_head"], base);
    let active = rolling();
    run(&mut active.engine(CLAIM));
    advance(&active, "uv.lock");
    assert!(denied(&mut active.engine(PREVIEW)).contains("active_claim"));
    let pinned = Fixture::authorized();
    assert!(denied(&mut pinned.engine(PREVIEW)).contains("rolling_required"));
}

#[test]
fn outside_agent_scope_needs_verified_merge() {
    let f = rolling();
    let old = f.git(&["rev-parse", "HEAD"]);
    let head = advance(&f, "docs/guide.md");
    assert!(denied(&mut f.engine(CLAIM)).contains("rolling_policy_changed"));
    let gh = f.0.join("bin/gh");
    let script = fs::read_to_string(&gh).unwrap().replace(
        "case \"$*\" in",
        r#"case "$*" in
    *"/commits/"*"/pulls"*) echo '[{"number":42}]' ;;
    *"/pulls/42"*) cat "$HOME/merge" ;;"#,
    );
    fs::write(gh, script).unwrap();
    let mut pr = json!({"number":42,"merged":true,"base":{"ref":"main","repo":{"full_name":"example/widgets"}},"merge_commit_sha":head,"merged_by":{"type":"User","login":"stranger"}});
    f.write("merge", pr.clone());
    assert!(denied(&mut f.engine(CLAIM)).contains("rolling_policy_changed"));
    assert_eq!(queue(&f)["rolling_head"], old);
    pr["merged_by"]["login"] = json!("maintainer");
    f.write("merge", pr);
    let a = run(&mut f.engine(CLAIM));
    assert_eq!(a["base_sha"], head);
    let wt = checkout(&f, &a);
    let mut init = f.engine(&[
        "init",
        "--claim",
        a["claim_id"].as_str().unwrap(),
        "--host",
        "test",
    ]);
    run(init.current_dir(&wt));
    fs::write(wt.join("docs/guide.md"), "outside").unwrap();
    assert!(
        denied(f.engine(&["preflight"]).current_dir(&wt)).contains("forbidden_or_sensitive_change")
    );
}

#[test]
fn base_review_refuses_executables_and_dirty_checkouts() {
    let f = rolling();
    let before = queue(&f);
    advance(&f, "uv.lock");
    let p = run(&mut f.engine(PREVIEW));
    fs::write(f.0.join("repo/uv.lock"), "dirty").unwrap();
    assert!(denied(&mut accept(&f, &p)).contains("clean_base_checkout_required"));
    f.git(&["add", "--chmod=+x", "uv.lock"]);
    f.git(&["commit", "-m", "executable"]);
    f.git(&["push", "origin", "main"]);
    let p = run(&mut f.engine(PREVIEW));
    assert!(denied(&mut accept(&f, &p)).contains("unsupported_base_change"));
    assert_eq!(queue(&f), before);
}

#[test]
fn review_rejects_replaced_grant_and_rollback() {
    let f = rolling();
    let old = f.git(&["rev-parse", "HEAD"]);
    advance(&f, "uv.lock");
    let p = run(&mut f.engine(PREVIEW));
    f.terminal(true);
    let next = advance(&f, "docs/text.md");
    assert!(denied(&mut accept(&f, &p)).contains("stale_base_review"));
    f.git(&["push", "origin", &format!("+{old}:refs/heads/main")]);
    assert!(denied(&mut f.engine(PREVIEW)).contains("rolling_history_changed"));
    assert_ne!(queue(&f)["rolling_head"], next);
}
