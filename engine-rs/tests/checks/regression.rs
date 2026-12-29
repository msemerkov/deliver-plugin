use super::*;
pub(super) fn target() -> Value {
    json!({"format":"junit","id":"test.py","path":"test.py"})
}
// The fixture is a test runner, not an interpreter. test.py contains one
// scenario name; on replay its first line is read in the detached checkout.
pub(super) const RUNNER: &str = r#"
read -r action < test.py
read -r value < product
failure='<failure type="AssertionError" message="broken"/>'
case "$action" in
fixed) if [ "$value" = fixed ]; then failure=''; fi ;;
import) failure='<error type="ModuleNotFoundError" message="broken"/>'; echo ModuleNotFoundError >&2 ;;
runtime) failure='<error type="RuntimeError" message="broken"/>' ;;
print) echo broken; exit 1 ;;
other) failure='<failure type="AssertionError" message="other"/>' ;;
intermediate) if [ "$value" != intermediate ]; then failure=''; fi ;;
pass) failure='' ;;
drift) printf oops > product ;;
*) exit 2 ;;
esac
printf '<testsuite><testcase name="test.py" file="test.py">%s</testcase></testsuite>' "$failure" > "$DELIVER_TEST_REPORT"
if [ -n "$failure" ]; then echo "$failure" >&2; exit 1; fi
"#;
fn start(build: bool) -> (Flow, Value) {
    let f = Flow::new();
    let mut profile = json!({"test":shell(RUNNER),"regression":target()});
    if build {
        profile["build"] = shell("echo broken >&2; exit 1");
    }
    let v = f.start(profile, "tests-first", "light");
    f.put("test.py", "fixed");
    (f, v)
}
fn implement(f: &Flow, v: &Value) -> Value {
    let red = f.advance(v);
    f.put("product", "fixed");
    f.advance(&red)
}
fn logs(dir: &Path, suffix: &str) -> Vec<PathBuf> {
    let mut paths = Vec::new();
    for entry in fs::read_dir(dir).unwrap() {
        let path = entry.unwrap().path();
        if path.is_dir() {
            paths.extend(logs(&path, suffix))
        } else if path.to_str().unwrap().ends_with(suffix) {
            paths.push(path);
        }
    }
    paths
}

#[test]
fn test_import_error_retry_replay() {
    use sha2::{Digest, Sha256};
    let (f, init) = start(false);
    f.put("test.py", "import");
    let bad = f.event(&init, "red", Some("expected_failure_missing"));
    f.put("test.py", "fixed");
    let good = f.advance(&init);
    let ok = &good["last_checks"]["test"];
    assert_ne!(bad["log"], ok["log"]);
    assert!(read(f.s.wt.join(bad["log"].as_str().unwrap())).contains("ModuleNotFoundError"));
    for key in [&bad["log"], &ok["log"]] {
        let log = f.s.wt.join(key.as_str().unwrap());
        let meta = doc(log.with_extension("json"));
        assert_eq!(meta["exit"], 1);
        assert_eq!(&meta["log"], key);
        assert_eq!(
            meta["sha256"],
            format!("{:x}", Sha256::digest(fs::read(log).unwrap()))
        );
        assert!(!meta["reason"].as_str().unwrap().is_empty());
    }
    assert_eq!(f.advance(&init)["duplicate"], true);
    assert_eq!(logs(&f.s.data, ".log").len(), 2);
    let proof = f.cmd(&["evidence"]);
    let attempts = proof["attempts"].as_array().unwrap();
    assert_eq!(attempts.len(), 2);
    assert_eq!(attempts[0]["accepted"], false);
    assert_eq!(attempts[1]["accepted"], true);
    assert_eq!(attempts[0]["rejected"], true);
    assert_eq!(
        attempts[0]["checks"]["test"]["reason"],
        "expected_failure_missing"
    );
}
#[test]
fn test_recover_missing_red_log() {
    let (f, init) = start(false);
    let red = f.advance(&init);
    f.put("product", "fixed");
    let review = f.advance(&f.advance(&red));
    f.reports(&review);
    let gate = f.advance(&review);
    fs::remove_file(
        f.s.wt
            .join(red["last_checks"]["test"]["log"].as_str().unwrap()),
    )
    .unwrap();
    f.event(&gate, "approve", Some("invalid_red"));
    assert!(f.advance(&f.send(&gate, "invalidate"))["last_checks"]["recheck"].is_object());
}
#[test]
fn test_invalidated_red_uses_original_head() {
    let (f, init) = start(false);
    let red = f.advance(&init);
    let state = f.load();
    let head = &state["red_evidence"]["base_head"];
    assert_eq!(head, f.s.git(&["rev-parse", "HEAD"]).as_str());
    f.put("product", "intermediate");
    let retry = f.send(&red, "invalidate");
    assert_eq!(retry["step"], "red");
    assert_eq!(retry["instructions"]["section"], "RED");
    assert!(retry["instructions"]["required_evidence"]
        .as_array()
        .unwrap()
        .contains(&json!("expected_failure")));
    f.put("test.py", "intermediate");
    f.event(&retry, "red", Some("expected_failure_missing"));
    assert_eq!(read(f.s.wt.join("product")), "intermediate");
    f.put("test.py", "fixed\n# fixed scenario");
    let green = implement(&f, &retry);
    assert_eq!(&f.load()["red_evidence"]["base_head"], head);
    assert_eq!(f.advance(&green)["step"], "review");
    f.s.assert_main_intact();
}
#[test]
fn test_changed_test_replays_on_base() {
    let (f, init) = start(false);
    let green = implement(&f, &init);
    f.put("test.py", "pass");
    let retry = f.send(&green, "invalidate");
    assert!(retry["instructions"]["required_evidence"]
        .as_array()
        .unwrap()
        .contains(&json!("regression_passed")));
    let failure = f.event(&retry, "green", Some("expected_failure_missing"));
    assert!(failure["log"].as_str().unwrap().contains("recheck"));
    let now = f.cmd(&["--compact", "next"]);
    assert_eq!(now["step"], "green");
    assert!(!now["instructions"]["actions"]
        .as_array()
        .unwrap()
        .contains(&json!("approve")));
    assert_eq!(read(f.s.wt.join("product")), "fixed");
    f.put("test.py", "fixed\n# corrected test");
    assert_eq!(f.advance(&f.send(&retry, "invalidate"))["step"], "review");
    let state = f.load();
    let proof = &state["red_evidence"];
    assert_eq!(
        proof["test_hash"],
        state["last_checks"]["test"]["test_hash"]
    );
    let log = proof["log"].as_str().unwrap();
    assert!(log.contains("recheck"));
    assert!(read(f.s.wt.join(log)).contains("AssertionError"));
    f.s.assert_main_intact();
}
#[test]
fn test_non_assertions() {
    let (f, init) = start(false);
    for marker in ["runtime", "print", "other", "pass"] {
        f.put("test.py", marker);
        f.event(&init, "red", Some("expected_failure_missing"));
    }
}
#[test]
fn test_drift_rejects_even_valid_assertion() {
    let (f, init) = start(false);
    f.put("test.py", "drift");
    f.event(&init, "red", Some("changed_during_action"));
    let refusal = logs(&f.s.data, "rejected.json");
    assert_eq!(refusal.len(), 1);
    assert_eq!(doc(&refusal[0])["reason"], "changed_during_action");
    assert!(read(refusal[0].with_file_name("test.log")).contains("AssertionError"));
}
#[test]
fn test_build_failure_is_not_test_evidence() {
    let (f, init) = start(true);
    let result = f.send(&implement(&f, &init), "run");
    assert_eq!(result["failed_checks"], json!(["build"]));
    assert_eq!(result["step"], "implement");
    assert_eq!(result["last_checks"]["build"]["reason"], "command_failed");
}
#[test]
fn test_old_red_cannot_reach_gate_b() {
    let (f, init) = start(false);
    let review = f.advance(&implement(&f, &init));
    let mut state = f.load();
    state["red_evidence"]
        .as_object_mut()
        .unwrap()
        .remove("test_hash")
        .unwrap();
    f.persist(state);
    f.reports(&review);
    f.event(&review, "review", Some("regression_mismatch"));
    assert!(f.advance(&f.send(&review, "invalidate"))["last_checks"]["recheck"].is_object());
}
#[test]
fn test_junit_target_must_run() {
    let f = Flow::new();
    let runner = shell(
        r#"IFS= read -r value < .agents/deliver/case
if [ -n "$value" ]; then printf '<testsuite>%s</testsuite>' "$value" > "$DELIVER_TEST_REPORT"; fi
case "$value" in *failure*|*error*) exit 1 ;; esac"#,
    );
    let init = f.start(
        json!({"test":runner,"regression":{"format":"junit","id":"Calc.target","path":"test.py"}}),
        "tests-first",
        "light",
    );
    f.put("test.py", "fixed");
    let test =
        |body: &str| format!(r#"<testcase classname="Calc" name="target">{body}</testcase>"#);
    let failure = test(r#"<failure type="AssertionError" message="broken"/>"#);
    for case in [
        test(r#"<error message="broken"/>"#),
        test("<failure>broken</failure>"),
        failure.replace("target", "other"),
        failure.repeat(2),
    ] {
        f.write("case", &case);
        f.event(&init, "red", Some("expected_failure_missing"));
    }
    f.write("case", &failure);
    let green = implement(&f, &init);
    for case in [
        String::new(),
        "<properties/>".into(),
        test("<skipped/>"),
        test("").replace("target", "other"),
    ] {
        f.write("case", &case);
        f.event(&green, "green", Some("target_not_passed"));
    }
    f.write("case", &test(""));
    assert_eq!(f.advance(&green)["step"], "review");
}

#[test]
fn pytest_junit_red() {
    for message in [
        "assert (500, 201) == (400, 400)",
        "AssertionError: invalid status&#10;assert (500, 201) == (400, 400)",
    ] {
        let f = Flow::new();
        let runner = shell(&format!(
            r#"printf '%s' '<testsuite tests="4" failures="1" errors="0"><testcase name="test.py"><failure message="{message}">E       assert (500, 201) == (400, 400)</failure></testcase><testcase name="a"/><testcase name="b"/><testcase name="c"/></testsuite>' > "$DELIVER_TEST_REPORT"; exit 1"#
        ));
        let init = f.start(json!({"test":runner,"regression":target(),"expected_failure":"assert (500, 201) == (400, 400)"}),"tests-first","light");
        f.put("test.py", "test");
        assert_eq!(f.advance(&init)["step"], "implement");
    }
}

#[test]
fn retry_red_handoff() {
    let f = Flow::new();
    let init = f.start(
        json!({"test":shell(RUNNER), "tests":["test.py","helper.py"],"regression":target()}),
        "tests-first",
        "light",
    );
    let args = ["handoff", "--role", "tester"];
    f.put("test.py", "other");
    f.call(&args, Some("outside_scope"));
    let bad = f.event(&init, "red", Some("expected_failure_missing"));
    let state = f.load();
    f.cmd(&args);
    assert_eq!(f.load(), state);
    assert_eq!(read(f.s.wt.join("test.py")), "other");
    f.call(&["preflight"], Some("outside_scope"));
    f.put("helper.py", "changed");
    f.call(&args, Some("red_test_hash_mismatch"));
    fs::remove_file(f.s.wt.join("helper.py")).unwrap();
    f.put("product", "unexpected");
    f.call(&args, Some("outside_scope:product"));
    f.put("product", "initial");
    f.put("test.py", "import");
    f.call(&args, Some("red_test_hash_mismatch"));
    let second = f.event(&init, "red", Some("expected_failure_missing"));
    f.cmd(&args);
    f.put("test.py", "other");
    f.call(&args, Some("red_test_hash_mismatch"));
    f.put("test.py", "import");
    let latest =
        f.s.wt
            .join(second["log"].as_str().unwrap())
            .with_extension("json");
    fs::remove_file(latest).unwrap();
    f.call(&args, Some("outside_scope"));
    f.s.git(&["add", "test.py"]);
    f.call(&args, Some("HEAD_or_index_changed"));
    assert_eq!(bad["diagnostic"]["detail"], "marker_missing");
}

#[test]
fn red_reports_specific_rejections() {
    let f = Flow::new();
    let runner = shell(
        r#"echo broken; IFS= read -r value < .agents/deliver/case; printf '%s' "$value" > "$DELIVER_TEST_REPORT"
case "$value" in *collection*) exit 2 ;; *) exit 1 ;; esac"#,
    );
    let init = f.start(
        json!({"test":runner,"regression":target()}),
        "tests-first",
        "light",
    );
    f.put("test.py", "test");
    for (body, detail) in [
        ("<error type='ModuleNotFoundError'/>","import_error"),
        ("<error message='collection failure'>ImportError while importing test module 'test.py'.</error>", "import_error"),
        ("<error message='failed on setup'/>","test_error"),
        ("<failure type='RuntimeError' message='assert broken'/>","not_assertion"),
        ("<failure message='runtime'>assert broken</failure>","not_assertion"),
        ("<failure message='assertion broken'/>","not_assertion"),
        ("<failure message='assert false'/>","marker_missing"),
        ("<failure>assert broken</failure>", "not_assertion"),
        ("<failure message='assert broken'/></testcase><testcase name='other'><failure message='assert broken'/>","multiple_failures"),
        ("</testcase><testcase name='other'><failure message='assert broken'/>","wrong_failure_target"),
    ] {
        f.write("case",&format!("<testsuite><testcase name='test.py'>{body}</testcase></testsuite>"));
        let bad = f.event(&init,"red",Some("expected_failure_missing"));
        assert_eq!(bad["diagnostic"]["detail"],detail,"{bad}");
        let proof = f.cmd(&["evidence"]);
        let last = proof["attempts"].as_array().unwrap().last().unwrap();
        assert_eq!(last["checks"]["test"]["detail"], detail);
    }
}
