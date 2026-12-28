use super::*;
fn check(id: &str, code: i32, required: bool) -> Value {
    json!({"id":id,"required":required,"argv":shell(&format!("echo {id} >> .agents/deliver/trace; exit {code}"))})
}
fn required(id: &str) -> Value {
    check(id, 0, true)
}
impl Flow {
    fn trace(&self) -> String {
        read(self.s.data.join("trace"))
    }
    pub(super) fn green(&self, first: &Value) -> Value {
        self.put("product", "fixed");
        let mut v = self.advance(first);
        if v["step"] == "tests" {
            self.put("test.py", "pass");
            v = self.advance(&v);
        }
        assert_eq!(v["step"], "green");
        let guide = &v["instructions"];
        assert_eq!(guide["section"], "GREEN");
        assert_eq!(guide["required_roles"], json!(["engine"]));
        assert!(guide["required_evidence"]
            .as_array()
            .unwrap()
            .contains(&json!("required_checks_passed")));
        v
    }
    fn named(&self, checks: Value) -> Value {
        self.start(
            json!({"test":required("test")["argv"],"local_checks":checks}),
            "code-first",
            "light",
        )
    }
}

#[test]
fn test_ci_is_advisory() {
    let f = Flow::new();
    symlink("/bin/sh", f.s.root.join("tools/sh")).unwrap();
    fs::create_dir_all(f.s.wt.join(".github/workflows")).unwrap();
    f.put(
        ".github/workflows/test.yml",
        "jobs:\n  test:\n    steps:\n      - run: sh lint.sh\n      - run: sh other.sh\n",
    );
    f.put("lint.sh", "echo lint >> .agents/deliver/trace");
    f.put("other.sh", ": > .agents/deliver/unconfirmed");
    f.s.git(&["add", "."]);
    f.s.git(&["commit", "-m", "workflow"]);
    let init = f.named(json!([{"id":"lint","argv":["sh","lint.sh"],"required":true}]));
    assert_eq!(f.cmd(&["analyze"])["missing_local"], json!(["sh other.sh"]));
    assert!(!f.s.data.join("trace").exists());
    f.advance(&f.green(&init));
    assert_eq!(f.trace(), "test\nlint\n");
    assert!(!f.s.data.join("unconfirmed").exists());
}

#[test]
fn test_cleanup_only_configured_checks() {
    let f = Flow::new();
    let review = f.advance(&f.green(&f.named(json!([required("style-1")]))));
    let log =
        f.s.wt
            .join(review["last_checks"]["style-1"]["log"].as_str().unwrap());
    assert!(log.is_file());
    let notes = log.with_file_name("notes.json");
    save(&notes, "keep");
    f.send(&review, "abort");
    let mut state = f.load();
    state["journal"].as_array_mut().unwrap().last_mut().unwrap()["at"] =
        json!("2000-01-01T00:00:00Z");
    f.persist(state);
    f.cmd(&["prune-logs"]);
    assert!(!log.exists());
    assert_eq!(read(notes), "keep");
}

#[test]
fn test_legacy_plan_and_replay() {
    let f = Flow::new();
    let mut config = json!({});
    let names = ["build", "test", "coverage"];
    for name in names {
        config[name] = required(name)["argv"].clone();
    }
    let init = f.start(config, "code-first", "light");
    assert_eq!(init["local_checks"], json!(names.map(required)));
    let green = f.green(&init);
    assert_eq!(f.advance(&green)["step"], "review");
    assert_eq!(f.advance(&green)["duplicate"], true);
    assert_eq!(f.trace(), "build\ntest\ncoverage\n");
}

#[test]
fn test_required_failure() {
    let f = Flow::new();
    let green = f.green(&f.named(json!([check("lint", 1, true), required("typecheck")])));
    let reply = f.send(&green, "run");
    assert_eq!(reply["step"], "implement");
    assert_eq!(reply["instructions"]["section"], "Implementation");
    assert!(!reply["instructions"]["actions"]
        .as_array()
        .unwrap()
        .contains(&json!("approve")));
    assert_eq!(reply["failed_checks"], json!(["lint"]));
    assert_eq!(f.trace(), "test\nlint\n");
}

#[test]
fn test_required_skip() {
    let f = Flow::new();
    let reply = f.advance(&f.green(&f.named(json!([check("typecheck", 77, true)]))));
    assert_eq!(reply["step"], "implement");
    assert_eq!(reply["last_checks"]["typecheck"]["reason"], "skipped");
}

#[test]
fn test_optional_failures_and_gate_evidence() {
    let f = Flow::new();
    let items = json!([check("lint",1,false),{"id":"audit","required":false,"argv":["missing-112"]},required("typecheck")]);
    let init = f.named(items.clone());
    assert_eq!(
        init["local_checks"],
        json!([required("test"), items[0], items[1], items[2]])
    );
    let result = f.send(&f.green(&init), "run");
    assert_eq!(result["step"], "review");
    assert!(result.get("failed_checks").is_none());
    let failures = json!(["lint", "audit"]);
    assert_eq!(result["optional_failures"], failures);
    let records = &result["last_checks"];
    assert_eq!(records["lint"]["required"], false);
    assert_eq!(records["audit"]["reason"], "command_start_failed");
    assert!(f
        .s
        .wt
        .join(records["audit"]["log"].as_str().unwrap())
        .exists());
    assert_eq!(f.trace(), "test\nlint\ntypecheck\n");
    f.reports(&result);
    assert_eq!(f.advance(&result)["step"], "gate_b");
    let resumed = f.cmd(&["resume"]);
    assert_eq!(&resumed["last_checks"], records);
    assert_eq!(resumed["optional_failures"], failures);
    let proof = f.cmd(&["evidence"]);
    assert_eq!(proof["optional_failures"], failures);
    assert_eq!(proof["blockers"], json!([]));
    fs::remove_file(f.s.wt.join(records["typecheck"]["log"].as_str().unwrap())).unwrap();
    assert!(f.cmd(&["evidence"])["blockers"]
        .as_array()
        .unwrap()
        .contains(&json!("invalid_artifact:typecheck")));
    f.s.assert_main_intact();
}

#[test]
fn test_optional_timeout() {
    let f = Flow::new();
    let init = f.start(
        json!({"test":required("test")["argv"],"timeout":1,
    "local_checks":[{"id":"audit","required":false,"argv":["/bin/sleep","5"]},required("lint")]}),
        "code-first",
        "light",
    );
    let result = f.advance(&f.green(&init));
    assert_eq!(result["step"], "review");
    assert_eq!(result["optional_failures"], json!(["audit"]));
    assert_eq!(result["last_checks"]["audit"]["reason"], "command_timeout");
    assert_eq!(result["last_checks"]["lint"]["exit"], 0);
}

#[test]
fn test_old_state_cannot_execute_ignored_command() {
    let f = Flow::new();
    let green = f.green(&f.start(
        json!({"test":required("test")["argv"]}),
        "code-first",
        "light",
    ));
    let mut state = f.load();
    state
        .as_object_mut()
        .unwrap()
        .remove("local_checks")
        .unwrap();
    state["config"]["local_checks"] = json!([required("lint")]);
    f.persist(state.clone());
    f.event(&green, "green", Some("unconfirmed_local_checks"));
    assert!(!f.s.data.join("trace").exists());
    state["config"]
        .as_object_mut()
        .unwrap()
        .remove("local_checks");
    f.persist(state);
    assert_eq!(f.advance(&green)["step"], "review");
    assert_eq!(f.trace(), "test\n");
}
#[test]
fn test_missing_lint_at_review() {
    let f = Flow::new();
    let review = f.advance(&f.green(&f.named(json!([required("lint")]))));
    f.reports(&review);
    let mut state = f.load();
    state["last_checks"]
        .as_object_mut()
        .unwrap()
        .remove("lint")
        .unwrap();
    f.persist(state);
    f.event(
        &review,
        "review",
        Some("required_local_check_not_passed:lint"),
    );
    assert_eq!(f.send(&review, "invalidate")["step"], "green");
}
#[test]
fn test_named_test_only_red() {
    let f = Flow::new();
    let init=f.start(json!({"local_checks":[required("lint"),{"id":"test","required":true,"argv":shell(regression::RUNNER)}],
    "regression":regression::target()}),"tests-first","light");
    f.put("test.py", "fixed");
    let red = f.advance(&init);
    assert!(!f.s.data.join("trace").exists());
    f.cmd(&["validate-state"]);
    crate::schema::check(&f.s, true, &doc(&f.state));
    let review = f.advance(&f.green(&red));
    assert_eq!(review["step"], "review");
    assert_eq!(f.trace(), "lint\n");
    assert_eq!(
        review["last_checks"]["test"]["test_hash"],
        red["last_checks"]["test"]["test_hash"]
    );
}

fn step(name: &str, code: &str, required: bool) -> Value {
    json!({"id":name,"required":required,"argv":shell(code)})
}
#[test]
fn test_drift_between_checks() {
    let f = Flow::new();
    let plan = json!([
        step("prepare", "printf temp > product", true),
        step(
            "test",
            "read -r value < product; [ \"$value\" = temp ]",
            true
        ),
        step("cleanup", "printf fixed > product", true)
    ]);
    let green = f.green(&f.start(json!({"local_checks":plan}), "code-first", "light"));
    f.event(&green, "green", Some("changed_during_action"));
    assert_eq!(f.cmd(&["next"])["revision"], green["revision"]);
    assert_eq!(read(f.s.wt.join("product")), "temp");
    let evidence = f.cmd(&["evidence"]);
    let checks = evidence["attempts"][0]["checks"].as_object().unwrap();
    assert_eq!(checks.len(), 1);
    assert!(checks.contains_key("prepare"));
}
#[test]
fn test_optional_drift_between_checks() {
    let f = Flow::new();
    f.write("plan.md", "approved");
    let plan = json!([
        step(
            "format",
            "printf changed > .agents/deliver/plan.md; exit 1",
            false
        ),
        step("test", "printf approved > .agents/deliver/plan.md", true)
    ]);
    let green = f.green(&f.start(json!({"local_checks":plan}), "code-first", "light"));
    f.event(&green, "green", Some("changed_during_action"));
    assert_eq!(read(f.s.data.join("plan.md")), "changed");
}

#[test]
fn no_implicit_script_adapter() {
    use std::os::unix::fs::PermissionsExt;
    let f = Flow::new();
    let tool = f.s.root.join("tools/python3");
    save(
        &tool,
        "#!/bin/sh\n: > .agents/deliver/unexpected-interpreter\n",
    );
    fs::set_permissions(&tool, fs::Permissions::from_mode(0o700)).unwrap();
    f.put("test.py", "assert False, 'broken'");
    for argv in [
        json!(["python3", "test.py"]),
        json!(["python3", "-B", "test.py"]),
    ] {
        let config = json!({"product":["product"],"tests":["test.py"],"expected_failure":"broken","test":argv});
        f.write("config.json", &config.to_string());
        let reply = f.call(
            &[
                "init",
                "--config",
                ".agents/deliver/config.json",
                "--host",
                "test",
                "--class",
                "patch",
                "--route",
                "light",
                "--base",
                "main",
                "--order",
                "tests-first",
                "--data-class",
                "fixture",
            ],
            Some("regression_report_required"),
        );
        assert_eq!(
            reply["diagnostic"]["next_action"],
            "configure_regression_report"
        );
        assert!(!f.state.exists());
        assert!(!f.s.data.join("unexpected-interpreter").exists());
    }
    f.s.assert_main_intact();
}
