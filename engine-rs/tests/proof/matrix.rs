use super::*;
const PLAN: &str = "1. normalize\n2. reject duplicates\n3. preserve input";
impl Case {
    fn mapping(&self, v: &Value) {
        save(self.s.data.join("matrix.json"), v);
    }
    fn report(&self, v: &Value) {
        save(self.s.data.join("cases"), v);
    }
    fn matrix(&mut self) -> Value {
        self.expect(&["matrix"])
    }
    fn prepare(&mut self) -> (Value, Value) {
        let state = self.green("pass");
        let mut draft = self.expect(&["matrix", "--template"]);
        draft["format"] = json!("pytest");
        draft["requirements"][0]["tests"] = json!(["test.py::one"]);
        draft["requirements"][1]["tests"] = json!(["test.py::one", "test.py::two"]);
        draft["requirements"][2]["gap"] = json!("manual verification");
        self.mapping(&draft);
        (state, draft)
    }
    fn cases(&self, names: &[&str]) {
        let tests: Vec<_> = names
            .iter()
            .map(|n| {
                let outcome = if *n == "two" { "skipped" } else { "passed" };
                json!({"nodeid":format!("test.py::{n}"), "outcome":outcome,
                "call":{"outcome":"passed"}, "stdout":"sensitive runner detail"})
            })
            .collect();
        self.report(&json!({"tests":tests}))
    }
    fn rerun(&mut self, green: &Value) -> Value {
        let review = self.advance(green);
        self.matrix();
        self.event(&review, "invalidate", None)
    }
}

#[test]
fn test_invalid_claims() {
    let mut c = Case::new("test_invalid_claims", PLAN, false);
    let (green, mut draft) = c.prepare();
    for field in ["flow_id", "spec_hash", "contract_hash"] {
        let mut bad = draft.clone();
        bad[field] = json!("other");
        c.mapping(&bad);
        c.event(&green, "green", Some("stale_matrix"));
    }
    draft["requirements"][0]["status"] = json!("covered");
    c.mapping(&draft);
    c.event(&green, "green", Some("invalid_matrix_requirement"));
}

#[test]
fn test_spec_inventory() {
    let mut c = Case::new("test_spec_inventory", PLAN, false);
    c.init(true);
    fs::write(
        c.s.data.join("spec.md"),
        "## Behaviour\n- B1 WHEN a\n- B2 WHEN b\n## Unchanged\n- U1 WHILE c\n",
    )
    .unwrap();
    fs::set_permissions(c.s.data.join("spec.md"), fs::Permissions::from_mode(0o644)).unwrap();
    c.expect(&["matrix", "--template"]);
    c.matrix();
}

#[test]
fn test_duplicate_contract_ids() {
    let mut c = Case::new("test_duplicate_contract_ids", PLAN, true);
    c.init(true);
    fs::write(c.s.wt.join("first.md"), "- B1 WHEN a\n- U1 WHILE b").unwrap();
    for id in ["B1", "U1"] {
        fs::write(c.s.wt.join("second.md"), format!("- {id} WHEN c")).unwrap();
        let before = inventory(&c.s.root);
        let reply = c.run(
            &["matrix", "--template"],
            Some(&format!("duplicate_requirement:{id}")),
        );
        assert_eq!(inventory(&c.s.root), before);
        assert_eq!(
            reply,
            json!({"accepted":false,"reason":format!("duplicate_requirement:{id}")})
        );
    }
    fs::write(c.s.wt.join("second.md"), "- B2 WHEN c").unwrap();
    for name in ["first.md", "second.md"] {
        fs::set_permissions(c.s.wt.join(name), fs::Permissions::from_mode(0o644)).unwrap();
    }
    c.expect(&["matrix", "--template"]);
}

#[test]
fn test_manual_mapping_cannot_hide_duplicate_contract() {
    let mut c = Case::new(
        "test_manual_mapping_cannot_hide_duplicate_contract",
        "- B1 WHEN a\n- B1 WHEN b",
        false,
    );
    let green = c.green("pass");
    let status = c.cmd(&["status"]);
    let mut draft =
        json!({"format":"pytest","requirements":[{"id":"B1","tests":["test.py::one"]}]});
    for key in ["flow_id", "spec_hash", "contract_hash"] {
        draft[key] = status[key].clone();
    }
    c.mapping(&draft);
    c.cases(&["one"]);
    c.event(&green, "green", Some("duplicate_requirement:B1"));
    assert_eq!(c.cmd(&["next"])["step"], "green");
    c.matrix();
}

#[test]
fn test_junit_and_jest_files_and_project_ids() {
    let mut c = Case::new("test_junit_and_jest_files_and_project_ids", PLAN, false);
    let (mut green, mut draft) = c.prepare();
    draft["requirements"] = json!([{"id":"AUTH-401","tests":["Login.valid"]}]);
    for format in ["junit", "jest"] {
        draft["format"] = json!(format);
        c.mapping(&draft);
        for path in ["test.py", "removed.py"] {
            if format == "junit" {
                fs::write(c.s.data.join("cases"),format!(r#"<testsuite><testcase classname="Login" name="valid" file="{path}"/></testsuite>"#)).unwrap();
            } else {
                c.report(&json!({"testResults":[{"name":c.s.wt.join(path),"assertionResults":[{"fullName":"Login.valid","status":"passed"}]}]}));
            }
            green = c.rerun(&green);
        }
    }
}

#[test]
fn test_jest_source_required() {
    let mut c = Case::new("test_jest_source_required", PLAN, false);
    let (mut green, mut draft) = c.prepare();
    draft["format"] = json!("jest");
    draft["requirements"] = json!([{"id":"P1","tests":["Login.valid"]}]);
    c.mapping(&draft);
    for mut suite in [
        json!({}),
        json!({"name":""}),
        json!({"name":null}),
        json!({"name":42}),
        json!({"name":"  "}),
    ] {
        suite["assertionResults"] = json!([{"fullName":"Login.valid","status":"passed"}]);
        c.report(&json!({"testResults":[suite]}));
        green = c.rerun(&green);
    }
}

#[test]
fn test_no_credit_for_removed_renamed_duplicate_or_missing_report() {
    let mut c = Case::new(
        "test_no_credit_for_removed_renamed_duplicate_or_missing_report",
        PLAN,
        false,
    );
    let (mut green, _) = c.prepare();
    for names in [&["one"][..], &["renamed"], &["one", "one"], &[]] {
        if names.is_empty() {
            fs::remove_file(c.s.data.join("cases")).unwrap();
        } else {
            c.cases(names);
        }
        green = c.rerun(&green);
        c.matrix();
    }
    c.cases(&["one"]);
    c.advance(&green);
    fs::remove_file(c.s.wt.join("test.py")).unwrap();
    assert_eq!(c.cmd(&["resume"])["matrix"]["status"], "stale");
    c.matrix();
}

#[test]
fn test_unreported_green_replaces_previous_matrix() {
    let mut c = Case::new(
        "test_unreported_green_replaces_previous_matrix",
        PLAN,
        false,
    );
    let (green, _) = c.prepare();
    c.cases(&["one"]);
    let review = c.advance(&green);
    assert_eq!(review["matrix"]["covered"], json!(["P1"]));
    let next = c.event(&review, "invalidate", None);
    for f in ["cases", "matrix.json"] {
        fs::remove_file(c.s.data.join(f)).unwrap();
    }
    c.advance(&next);
    c.matrix();
    c.matrix();
}

#[test]
fn test_light_gate_resume_and_replay() {
    let mut c = Case::new("test_light_gate_resume_and_replay", PLAN, false);
    let (green, _) = c.prepare();
    c.cases(&["one", "two"]);
    let review = c.advance(&green);
    let matrix = c.matrix();
    assert_eq!(
        matrix["report_sha256"],
        digest(&bytes(c.s.data.join("cases")))
    );
    assert_eq!(matrix["snapshot"], review["snapshot"]);
    assert_eq!(matrix["spec_hash"], review["spec_hash"]);
    assert_eq!(matrix["green_revision"], review["revision"]);
    c.review(&review, false);
    // Exercise the same conditional as flow-event-v2 for the covered row.
    let schema: Value =
        serde_json::from_str(include_str!("../../../schemas/flow-event-v2.schema.json")).unwrap();
    let rule = &schema["$defs"]["matrix"]["properties"]["requirements"]["items"];
    let valid = |row: &Value| {
        row["status"] != rule["if"]["properties"]["status"]["const"]
            || row["tests"].as_array().unwrap().iter().all(|test| {
                test["status"]
                    == rule["then"]["properties"]["tests"]["items"]["properties"]["status"]["const"]
            })
    };
    // Both the read-only and the execution suites use this test. Only the
    // persisted envelope includes the checksum in both suites.
    let mut doc: Value = serde_json::from_slice(&bytes(c.s.data.join("state.json"))).unwrap();
    crate::schema::check(&c.s, true, &doc);
    let row = &mut doc["journal"][3]["evidence"]["matrix"]["requirements"][0];
    assert!(valid(row));
    row["tests"][0]["status"] = json!("skipped");
    assert!(!valid(row));
    crate::schema::check(&c.s, false, &doc);
    for f in ["cases", "matrix.json"] {
        fs::remove_file(c.s.data.join(f)).unwrap();
    }
    c.session = "new-session";
    assert_eq!(
        c.cmd(&["resume", "--compact"])["matrix"]["covered"],
        json!(["P1"])
    );
    assert_eq!(c.advance(&green)["duplicate"], true);
    assert_eq!(c.matrix(), matrix);
    let saved = bytes(c.s.data.join("state.json"));
    fs::write(c.s.data.join("plan.md"), "1. new requirement").unwrap();
    assert_eq!(c.cmd(&["next"])["matrix"]["status"], "stale");
    c.matrix();
    assert_eq!(saved, bytes(c.s.data.join("state.json")));
}
