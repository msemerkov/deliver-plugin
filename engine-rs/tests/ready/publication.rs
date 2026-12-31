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

fn blocked_ci() -> (Fixture, PathBuf, Value) {
    let f = Fixture::authorized();
    let (wt, s) = approved(&f);
    replace_gh(&f, r#""conclusion":"SUCCESS""#, r#""conclusion":"FAILURE""#);
    replace_gh(
        &f,
        r#"*"/labels"*) echo 'unavailable' >&2; exit 1 ;;"#,
        r#"
  *"github.com user") echo '{"login":"maintainer"}' ;;
  *"/labels/needs-human"*) echo '[]' ;;
  *"/labels"*) echo '[{"name":"needs-human"}]' ;;"#,
    );
    let issue = |name: &str| -> Value {
        serde_json::from_slice(&fs::read(f.0.join(name)).unwrap()).unwrap()
    };
    let mut ticket = issue("issue2");
    let mut history = issue("events2");
    ticket["labels"]
        .as_array_mut()
        .unwrap()
        .push(json!({"name":"needs-human"}));
    history.as_array_mut().unwrap().push(json!({"event":"labeled","id":3,
        "actor":{"login":"maintainer"},"label":{"name":"needs-human"},"created_at":"2026-01-01T00:00:00Z"}));
    f.write("blocked-issue", ticket);
    f.write("blocked-history", history);
    replace_gh(
        &f,
        r#"*"/labels"*) echo"#,
        r#"*"/labels"*) cat "$HOME/blocked-issue" > "$HOME/issue2"; cat "$HOME/blocked-history" > "$HOME/events2"; echo"#,
    );
    let failed = run(&mut ship(&f, &wt, &s));
    assert_eq!(failed["ci_status"], "failed");
    (f, wt, failed)
}

#[test]
fn ready_recovers_same_publication_after_ci_rerun() {
    let (f, wt, failed) = blocked_ci();
    let status = || run(&mut f.engine(&["ready", "status"]));
    let before = status();
    let id = failed["claim_id"].as_str().unwrap();
    assert_eq!(before["claims"][id]["status"], "needs-human");
    replace_gh(&f, r#""conclusion":"FAILURE""#, r#""conclusion":"SUCCESS""#);
    let after = status();
    let claim = &after["claims"][id];
    assert_eq!(claim["status"], "pr-ready", "{claim}");
    assert_eq!(claim["step"], "done");
    assert_eq!(claim["ci_status"], "success");
    assert_eq!(claim["sync"], "confirmed");
    assert_eq!(claim["pushed_sha"], failed["pushed_sha"]);
    assert_eq!(claim["flow_id"], failed["flow_id"]);
    assert_eq!(claim["revision"], failed["revision"].as_u64().unwrap() + 1);
    assert_eq!(after, status());
    assert_eq!(run(&mut f.engine(CLAIM))["number"], 4);
    let trace = fs::read_to_string(f.0.join("trace")).unwrap();
    assert_eq!(trace.matches("/labels/needs-human").count(), 1);
    assert_eq!(trace.matches("pr create").count(), 1);
    let progress: Value =
        serde_json::from_slice(&fs::read(wt.join(".agents/deliver/progress.json")).unwrap())
            .unwrap();
    assert_eq!(progress["done"], true);
}

#[test]
fn ready_recovery_preserves_manual_label_and_rejects_drift() {
    let (f, _, failed) = blocked_ci();
    let id = failed["claim_id"].as_str().unwrap();
    let status = || run(&mut f.engine(&["ready", "status"]))["claims"][id].clone();
    replace_gh(&f, r#""conclusion":"FAILURE""#, r#""conclusion":"SUCCESS""#);
    let sha = fs::read_to_string(f.0.join("pr")).unwrap();
    fs::write(f.0.join("pr"), "a".repeat(40)).unwrap();
    assert_eq!(status()["status"], "needs-human");
    fs::write(f.0.join("pr"), sha).unwrap();
    let mut history: Value =
        serde_json::from_slice(&fs::read(f.0.join("events2")).unwrap()).unwrap();
    for (id, event) in [(4, "unlabeled"), (5, "labeled")] {
        history.as_array_mut().unwrap().push(json!({"event":event,"id":id,
            "actor":{"login":"maintainer"},"label":{"name":"needs-human"},"created_at":"2026-01-02T00:00:00Z"}));
    }
    f.write("events2", history);
    let claim = status();
    assert_eq!(claim["status"], "needs-human");
    assert_eq!(claim["ci_recovery_error"], "label_changed");
    assert!(!fs::read_to_string(f.0.join("trace"))
        .unwrap()
        .contains("/labels/needs-human"));
}

#[test]
fn ready_recovery_never_repeats_uncertain_label_delete() {
    let (f, _, failed) = blocked_ci();
    let id = failed["claim_id"].as_str().unwrap();
    replace_gh(&f, r#""conclusion":"FAILURE""#, r#""conclusion":"SUCCESS""#);
    replace_gh(
        &f,
        r#"*"/labels/needs-human"*) echo '[]'"#,
        r#"*"/labels/needs-human"*) exit 1"#,
    );
    for _ in 0..2 {
        let q = run(&mut f.engine(&["ready", "status"]));
        assert_eq!(q["claims"][id]["status"], "pr-ready");
        assert_eq!(q["claims"][id]["sync"], "failed_or_uncertain");
    }
    assert_eq!(
        fs::read_to_string(f.0.join("trace"))
            .unwrap()
            .matches("/labels/needs-human")
            .count(),
        1
    );
}

// One Actions run. Advance the attempt explicitly between independent ship calls.
fn capacity_fixture() -> (Fixture, PathBuf, Value) {
    let f = Fixture::authorized();
    let (wt, s) = approved(&f);
    f.write("attempt", json!(1));
    let script = fs::read_to_string(f.0.join("bin/gh")).unwrap();
    let view = script
        .lines()
        .find(|line| line.trim_start().starts_with(r#""pr view"*)"#))
        .unwrap();
    replace_gh(
        &f,
        view,
        r#"  "pr view"*|"pr checks"*|"run list"*|"api "*"/actions/runs/42"*)
    sha=$(cat "$HOME/pr")
    branch=$(/usr/bin/git branch --show-current)
    attempt=$(cat "$HOME/attempt")
    job=$((100 + attempt))
    lint=https://github.com/example/widgets/actions/runs/42/job/201
    peer=success
    peer_check=SUCCESS
    url="https://github.com/example/widgets/actions/runs/42/job/$job"
    result=failure
    unit=cancelled
    check=CANCELLED
    runner=null
    if [ -f "$HOME/green" ]; then
      result=success
      unit=success
      check=SUCCESS
      runner='"GitHub Actions 1"'
    fi
    case "$*" in
      "pr view"*) cat <<EOF
{"url":"https://github.com/example/widgets/pull/9","state":"OPEN","headRefName":"$branch","baseRefName":"main","isCrossRepository":false,"headRefOid":"$sha","labels":[],"statusCheckRollup":[
{"name":"lint","workflowName":"CI","detailsUrl":"$lint","status":"COMPLETED","conclusion":"$peer_check"},
{"name":"unit","workflowName":"CI","detailsUrl":"$url","status":"COMPLETED","conclusion":"$check"}]}
EOF
        ;;
      "pr checks"*) cat <<EOF
[{"name":"lint","workflow":"CI","link":"$lint","state":"$peer_check"},
{"name":"unit","workflow":"CI","link":"$url","state":"$check"}]
EOF
        ;;
      "run list"*) cat <<EOF
[{"databaseId":42,"workflowDatabaseId":7,"number":9,"attempt":$attempt,"headSha":"$sha","headBranch":"$branch","event":"pull_request","status":"completed","conclusion":"$result","createdAt":"2026-01-01T00:00:00Z","updatedAt":"2026-01-01T00:01:00Z"}]
EOF
        ;;
      */actions/runs/42/jobs?per_page=100*) cat <<EOF
{"total_count":2,"jobs":[
{"id":201,"run_id":42,"run_attempt":1,"head_sha":"$sha","runner_name":"GitHub Actions 2","name":"lint","status":"completed","conclusion":"$peer"},
{"id":$job,"run_id":42,"run_attempt":$attempt,"head_sha":"$sha","runner_name":$runner,"name":"unit","status":"completed","conclusion":"$unit"}]}
EOF
        ;;
      */actions/runs/42) cat <<EOF
{"id":42,"workflow_id":7,"run_attempt":$attempt,"event":"pull_request","head_branch":"$branch","head_sha":"$sha","head_repository":{"full_name":"example/widgets"},"repository":{"full_name":"example/widgets"},"status":"completed","conclusion":"$result"}
EOF
        ;;
      *) exit 2 ;;
    esac ;;
  "api "*"/check-runs/10"*"/annotations"*)
    echo '[{"annotation_level":"failure","message":"The job was not acquired by Runner of type hosted even after multiple attempts"}]' ;;
  "run rerun 42 --failed") exit 0 ;;"#,
    );
    (f, wt, s)
}

fn current_claim(f: &Fixture) -> Value {
    run(&mut f.engine(&["ready", "status"]))["claims"]
        .as_object()
        .unwrap()
        .values()
        .next()
        .unwrap()
        .clone()
}

fn reruns(f: &Fixture) -> Vec<String> {
    fs::read_to_string(f.0.join("trace"))
        .unwrap()
        .lines()
        .filter(|line| line.starts_with("run rerun "))
        .map(str::to_owned)
        .collect()
}

const HOSTED_FAILURE: &str = r#"{"annotation_level":"failure","message":"The job was not acquired by Runner of type hosted even after multiple attempts"}"#;
const MACOS_NOTICE: &str = r#"{"annotation_level":"notice","message":"Due to capacity constraints, jobs targeting macOS arm64 runners may experience longer queue times."}"#;

// GitHub Actions on macos-15 reports zero IDs and empty names before assignment.
fn hosted_capacity(f: &Fixture, annotations: &[&str]) {
    replace_gh(
        f,
        "runner=null",
        r#"runner='""'
    runner_fields='"runner_id":0,"runner_group_id":0,"runner_group_name":"","steps":[],'"#,
    );
    replace_gh(f, "unit=success", "unit=success\n      runner_fields=''");
    replace_gh(
        f,
        r#""runner_name":$runner,"name":"unit""#,
        r#""runner_name":$runner,${runner_fields}"name":"unit""#,
    );
    replace_gh(f, HOSTED_FAILURE, &annotations.join(","));
}

#[test]
fn capacity_retry_to_pr_ready() {
    let (f, wt, s) = capacity_fixture();
    hosted_capacity(&f, &[HOSTED_FAILURE, MACOS_NOTICE]);
    let pending = run(&mut ship(&f, &wt, &s));
    assert_eq!(
        pending["ci_status"], "running",
        "capacity cancellation must keep the claim active"
    );
    assert_eq!(pending["step"], "ci");
    assert_eq!(reruns(&f), ["run rerun 42 --failed"]);
    assert_eq!(run(&mut f.engine(CLAIM))["status"], "busy");

    // A cached result for attempt one cannot release the claim.
    f.write("green", json!(true));
    let pending = run(&mut ship(&f, &wt, &pending));
    assert_eq!(pending["step"], "ci");
    assert_eq!(pending["ci_status"], "running");
    assert_eq!(current_claim(&f)["status"], "claimed");
    assert_eq!(reruns(&f).len(), 1);

    // Only unit reruns. The successful lint job is still from attempt one.
    f.write("attempt", json!(2));
    let done = run(&mut ship(&f, &wt, &pending));
    assert_eq!(done["step"], "done");
    assert_eq!(done["ci_status"], "success");
    let claim = current_claim(&f);
    assert_eq!(claim["status"], "pr-ready");
    assert_eq!(
        claim["pushed_sha"],
        fs::read_to_string(f.0.join("pr")).unwrap().trim()
    );
    assert_eq!(reruns(&f).len(), 1);
    let trace = fs::read_to_string(f.0.join("trace")).unwrap();
    assert!(!trace.contains("/labels"));
    assert_eq!(run(&mut f.engine(CLAIM))["status"], "claimed");

    check_retry_permission();
    check_request_limit();
    check_wait_limit();
    check_uncertain_write();
    check_read_only_observation();
}

fn refuses_retry(f: &Fixture, wt: &Path, s: &Value) {
    let result = run(&mut ship(f, wt, s));
    assert_ne!(result["step"], "done");
    assert_eq!(current_claim(f)["status"], "needs-human");
    assert!(reruns(f).is_empty());
}

#[test]
fn queue_notice_alone_requires_intervention() {
    let (f, wt, s) = capacity_fixture();
    hosted_capacity(&f, &[MACOS_NOTICE]);
    refuses_retry(&f, &wt, &s);
}

#[test]
fn duplicate_queue_notice_requires_intervention() {
    let (f, wt, s) = capacity_fixture();
    hosted_capacity(&f, &[HOSTED_FAILURE, MACOS_NOTICE, MACOS_NOTICE]);
    refuses_retry(&f, &wt, &s);
}

#[test]
fn unknown_queue_notice_requires_intervention() {
    let (f, wt, s) = capacity_fixture();
    hosted_capacity(&f, &[HOSTED_FAILURE, MACOS_NOTICE]);
    replace_gh(&f, "longer queue times", "a different problem");
    refuses_retry(&f, &wt, &s);
}

#[test]
fn nonzero_runner_id_requires_intervention() {
    let (f, wt, s) = capacity_fixture();
    hosted_capacity(&f, &[HOSTED_FAILURE, MACOS_NOTICE]);
    replace_gh(&f, r#""runner_id":0"#, r#""runner_id":42"#);
    refuses_retry(&f, &wt, &s);
}

#[test]
fn assigned_runner_group_requires_intervention() {
    let (f, wt, s) = capacity_fixture();
    hosted_capacity(&f, &[HOSTED_FAILURE, MACOS_NOTICE]);
    replace_gh(&f, r#""runner_group_id":0"#, r#""runner_group_id":7"#);
    refuses_retry(&f, &wt, &s);
}

#[test]
fn recorded_steps_requires_intervention() {
    let (f, wt, s) = capacity_fixture();
    hosted_capacity(&f, &[HOSTED_FAILURE, MACOS_NOTICE]);
    replace_gh(&f, r#""steps":[]"#, r#""steps":[{"name":"checkout"}]"#);
    refuses_retry(&f, &wt, &s);
}

#[test]
fn manual_cancellation_requires_intervention() {
    let (f, wt, s) = capacity_fixture();
    replace_gh(
        &f,
        "The job was not acquired by Runner of type hosted even after multiple attempts",
        "The operation was canceled.",
    );
    refuses_retry(&f, &wt, &s);
}

#[test]
fn mixed_job_failure_requires_intervention() {
    let (f, wt, s) = capacity_fixture();
    replace_gh(&f, "peer=success", "peer=failure");
    replace_gh(&f, "peer_check=SUCCESS", "peer_check=FAILURE");
    refuses_retry(&f, &wt, &s);
}

#[test]
fn mismatched_run_sha_requires_intervention() {
    let (f, wt, s) = capacity_fixture();
    replace_gh(
        &f,
        r#""head_branch":"$branch","head_sha":"$sha""#,
        r#""head_branch":"$branch","head_sha":"0000000000000000000000000000000000000001""#,
    );
    refuses_retry(&f, &wt, &s);
}

fn check_retry_permission() {
    let f = Fixture::new();
    let display = f.terminal(true);
    assert!(display.contains("\"retry-ci-capacity\""), "{display}");

    let (f, wt, s) = capacity_fixture();
    let queue = fs::read_dir(f.0.join(".config/deliver/ready"))
        .unwrap()
        .next()
        .unwrap()
        .unwrap()
        .path()
        .join("queue.json");
    let mut data: Value = serde_json::from_slice(&fs::read(&queue).unwrap()).unwrap();
    let permissions = data["grant"]["permissions"].as_array_mut().unwrap();
    assert!(permissions.contains(&json!("retry-ci-capacity")));
    permissions.retain(|p| p != "retry-ci-capacity");
    fs::write(queue, data.to_string()).unwrap();
    intervention(&f, &wt, &s, 0);
}

// A blocked observation can return a terminal result or an explicit refusal.
fn intervention(f: &Fixture, wt: &Path, s: &Value, requests: usize) {
    let output = ship(f, wt, s).output().unwrap();
    assert!(matches!(output.status.code(), Some(0..=2)), "{output:?}");
    assert_eq!(current_claim(f)["status"], "needs-human", "{output:?}");
    assert_eq!(reruns(f).len(), requests);
}

fn check_request_limit() {
    let (f, wt, mut s) = capacity_fixture();
    for attempt in 1..=3 {
        f.write("attempt", json!(attempt));
        s = run(&mut ship(&f, &wt, &s));
        assert_eq!(s["ci_status"], "running");
        assert_eq!(reruns(&f), vec!["run rerun 42 --failed"; attempt]);
        assert_eq!(current_claim(&f)["status"], "claimed");
    }
    f.write("attempt", json!(4));
    intervention(&f, &wt, &s, 3);
}

fn check_wait_limit() {
    let (f, wt, s) = capacity_fixture();
    hosted_capacity(&f, &[MACOS_NOTICE, HOSTED_FAILURE]);
    replace_gh(&f, "result=failure", "result=cancelled");
    let mut pending = run(&mut ship(&f, &wt, &s));
    assert_eq!(reruns(&f).len(), 1);
    for poll in 1..=8 {
        pending = run(&mut ship(&f, &wt, &pending));
        assert_eq!(pending["ci_status"], "running", "poll {poll}");
        assert_eq!(current_claim(&f)["status"], "claimed");
        assert_eq!(reruns(&f).len(), 1);
    }
    intervention(&f, &wt, &pending, 1);
}

fn check_uncertain_write() {
    let (f, wt, s) = capacity_fixture();
    replace_gh(
        &f,
        r#""run rerun 42 --failed") exit 0"#,
        r#""run rerun 42 --failed") exit 1"#,
    );
    intervention(&f, &wt, &s, 1);
    denied(&mut ship(&f, &wt, &s));
    assert_eq!(reruns(&f).len(), 1);
}

fn check_read_only_observation() {
    let (f, wt, s) = capacity_fixture();
    let pending = run(&mut ship(&f, &wt, &s));
    assert_eq!(reruns(&f).len(), 1);
    f.write("attempt", json!(2));
    assert_eq!(current_claim(&f)["status"], "claimed");
    assert_eq!(reruns(&f).len(), 1);
    let observed = run(&mut action(
        &f,
        &wt,
        &pending,
        &["event", "ci"],
        "observe-only",
    ));
    assert_ne!(observed["step"], "done");
    assert_eq!(reruns(&f).len(), 1);
}

#[test]
fn incomplete_jobs_require_intervention() {
    let (f, wt, s) = capacity_fixture();
    replace_gh(&f, r#""total_count":2"#, r#""total_count":3"#);
    refuses_retry(&f, &wt, &s);
}

#[test]
fn assigned_runner_requires_intervention() {
    let (f, wt, s) = capacity_fixture();
    replace_gh(&f, "runner=null", r#"runner='"GitHub Actions 1"'"#);
    refuses_retry(&f, &wt, &s);
}
