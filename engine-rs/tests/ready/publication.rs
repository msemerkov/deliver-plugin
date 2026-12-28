use super::*;

fn approved(f: &Fixture) -> (PathBuf, Value) {
    let (wt, s) = reviewed(f);
    let next = run(&mut action(f, &wt, &s, &["ready", "decide"], "decision"));
    (wt, next)
}

fn ship(f: &Fixture, wt: &Path, s: &Value) -> Command {
    let mut c = action(f, wt, s, &["ship"], "");
    c.args(["--polls", "1"]);
    c
}

fn replace_gh(f: &Fixture, before: &str, after: &str) {
    let file = f.0.join("bin/gh");
    let script = fs::read_to_string(&file).unwrap();
    assert!(script.contains(before));
    fs::write(file, script.replace(before, after)).unwrap();
}

#[test]
fn push_excludes_local_tags() {
    let f = Fixture::authorized();
    f.git(&["config", "push.followTags", "true"]);
    f.git(&["tag", "-a", "private", "-m", "unapproved"]);
    let (wt, s) = approved(&f);
    assert_eq!(run(&mut ship(&f, &wt, &s))["step"], "done");
    assert_eq!(f.git(&["--git-dir=../bare", "tag", "-l"]), "");
}

#[test]
fn concurrent_branch_creation_stops_push() {
    let f = Fixture::authorized();
    let (wt, s) = approved(&f);
    fs::write(f.0.join("race"), "").unwrap();
    let err = denied(&mut ship(&f, &wt, &s));
    assert!(err.contains("git push failed"), "{err}");
    assert!(!f.0.join("pr").exists());
    assert_eq!(
        f.git(&[
            "--git-dir=../bare",
            "for-each-ref",
            "--format=%(objectname)",
            "refs/heads/deliver-ready"
        ]),
        f.git(&["rev-parse", "main"])
    );
}

fn stale_ci(change: &str, reason: &str) {
    let f = Fixture::authorized();
    let (wt, s) = approved(&f);
    replace_gh(
        &f,
        r#"*"/rules/"*|"run list"*)"#,
        &format!(
            r#"*"/rules/"*) {change}; echo '[]' ;;
  "run list"*)"#
        ),
    );
    let err = denied(&mut ship(&f, &wt, &s));
    assert!(err.contains(reason), "{err}");
    let status = run(&mut f.engine(&["ready", "status"]));
    assert_eq!(
        status["claims"]
            .as_object()
            .unwrap()
            .values()
            .next()
            .unwrap()["status"],
        "needs-human"
    );
}

#[test]
fn changed_pr_after_non_actions_checks_blocks_success() {
    stale_ci(
        r#"/usr/bin/git rev-parse HEAD^ > "$HOME/pr""#,
        "PR head changed",
    )
}

#[test]
fn stale_rollup_with_changed_remote_blocks_success() {
    stale_ci(
        r#"ref=$(/usr/bin/git symbolic-ref HEAD); /usr/bin/git --git-dir="$HOME/bare" update-ref "$ref" refs/heads/main"#,
        "unexpected_remote_head",
    )
}

fn follow_up() -> (Fixture, PathBuf, Value) {
    let f = Fixture::new();
    let mut p = policy();
    p["templates"]["patch"]["config"]["failure_checks"] = json!({"unit":"code"});
    f.write("policy.json", p);
    f.terminal(true);
    let (wt, s) = approved(&f);
    replace_gh(&f, r#""conclusion":"SUCCESS""#, r#""conclusion":"FAILURE""#);
    let mut next = run(&mut ship(&f, &wt, &s));
    replace_gh(&f, r#""conclusion":"FAILURE""#, r#""conclusion":"SUCCESS""#);
    fs::write(wt.join("src/widget"), "fixed\n").unwrap();
    for step in ["implement", "green", "review"] {
        assert_eq!(next["step"], step);
        if step == "review" {
            reports(&wt, &next);
        }
        next = run(&mut action(
            &f,
            &wt,
            &next,
            &["event", step],
            &format!("retry-{step}"),
        ));
    }
    let next = run(&mut action(
        &f,
        &wt,
        &next,
        &["ready", "decide"],
        "retry-decision",
    ));
    (f, wt, next)
}

#[test]
fn closed_pr_blocks_follow_up_before_push() {
    let (f, wt, s) = follow_up();
    replace_gh(&f, r#""state":"OPEN""#, r#""state":"CLOSED""#);
    let original = fs::read_to_string(f.0.join("pr")).unwrap();
    let err = denied(&mut ship(&f, &wt, &s));
    assert!(err.contains("pr_binding_changed"), "{err}");
    assert_eq!(fs::read_to_string(f.0.join("pr")).unwrap(), original);
}

#[test]
fn deleted_branch_is_not_recreated_by_follow_up() {
    let (f, wt, s) = follow_up();
    let reference = success(
        f.cmd("git")
            .current_dir(&wt)
            .args(["symbolic-ref", "HEAD"])
            .output()
            .unwrap(),
    );
    f.git(&["--git-dir=../bare", "update-ref", "-d", &reference]);
    let err = denied(&mut ship(&f, &wt, &s));
    assert!(err.contains("unexpected_remote_head"), "{err}");
    assert_eq!(
        f.git(&["--git-dir=../bare", "for-each-ref", &reference]),
        ""
    );
}

#[test]
fn follow_up_advances_the_same_open_pr() {
    let (f, wt, s) = follow_up();
    let original = fs::read_to_string(f.0.join("pr")).unwrap();
    assert_eq!(run(&mut ship(&f, &wt, &s))["step"], "done");
    assert_ne!(fs::read_to_string(f.0.join("pr")).unwrap(), original);
    assert_eq!(
        fs::read_to_string(f.0.join("trace"))
            .unwrap()
            .lines()
            .filter(|l| l.starts_with("pr create "))
            .count(),
        1
    );
}

#[test]
fn same_name_status_success_cannot_mask_skipped_check_run() {
    let f = Fixture::authorized();
    let (wt, s) = approved(&f);
    replace_gh(
        &f,
        r#""conclusion":"SUCCESS""#,
        r#""conclusion":"SKIPPED"},{"context":"unit","state":"SUCCESS""#,
    );
    let result = run(&mut ship(&f, &wt, &s));
    assert_ne!(result["step"], "done");
    let status = run(&mut f.engine(&["ready", "status"]));
    let claim = status["claims"]
        .as_object()
        .unwrap()
        .values()
        .next()
        .unwrap();
    assert_eq!(claim["status"], "needs-human");
    assert_eq!(claim["reason"], "required_check_skipped");
}
