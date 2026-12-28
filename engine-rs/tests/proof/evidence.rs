use super::*;

impl Case {
    fn gate(&self) -> Value {
        let green = self.green("print(\"private-output\")");
        let review = self.advance(&green);
        let gate = self.review(&review, true);
        assert_eq!(
            gate["last_checks"]["test"]["sha256"],
            digest(&bytes(self.log(&gate)))
        );
        gate
    }
    fn log(&self, gate: &Value) -> std::path::PathBuf {
        self.s
            .wt
            .join(gate["last_checks"]["test"]["log"].as_str().unwrap())
    }
    fn proof(&mut self) -> Value {
        self.expect(&["evidence"])
    }
}

#[test]
fn test_resume_and_read_only() {
    let mut c = Case::new("test_resume_and_read_only", "confirmed plan", false);
    let gate = c.gate();
    let proof = c.proof();
    assert_eq!(
        proof["checks"]["test"]["sha256"],
        gate["last_checks"]["test"]["sha256"]
    );
    assert!(!proof.to_string().contains("private-"));
    let mut doc = c.state();
    assert!(!doc.to_string().contains("private-demo"));
    crate::schema::check(&c.s, true, &doc);
    let e = &mut doc["journal"][4]["evidence"];
    let schema: Value =
        serde_json::from_str(include_str!("../../../schemas/flow-event-v2.schema.json")).unwrap();
    let required = schema["properties"]["evidence"]["dependentRequired"]["review_hash"]
        .as_array()
        .unwrap();
    let valid = |e: &Value| {
        e.get("review_hash").is_none()
            || required
                .iter()
                .all(|key| e.get(key.as_str().unwrap()).is_some())
    };
    assert!(valid(e));
    e.as_object_mut().unwrap().remove("issues");
    assert!(!valid(e));
    crate::schema::check(&c.s, false, &doc);
    c.session = "resume";
    for cmd in ["resume", "next"] {
        assert_eq!(
            c.cmd(&[cmd, "--compact"])["evidence"],
            "deliver-engine evidence"
        );
    }
    assert_eq!(c.proof(), proof);
    c.event(&gate, "approve", Some("operator_terminal_required"));
}

#[test]
fn test_log_drift_blocks_approval() {
    let mut c = Case::new("test_log_drift_blocks_approval", "confirmed plan", false);
    let gate = c.gate();
    let log = c.log(&gate);
    fs::write(&log, "changed").unwrap();
    for i in 0..2 {
        if i == 1 {
            fs::remove_file(&log).unwrap();
        }
        c.proof();
        assert!(!c.cmd(&["next"])["expected"]
            .as_array()
            .unwrap()
            .contains(&json!("approve")));
        c.event(
            &gate,
            "approve",
            Some("incomplete_gate_evidence:invalid_artifact:test"),
        );
    }
}

#[test]
fn test_missing_review_and_stale_tree() {
    let mut c = Case::new(
        "test_missing_review_and_stale_tree",
        "confirmed plan",
        false,
    );
    let gate = c.gate();
    let path = c.s.wt.join("product");
    fs::write(&path, "changed").unwrap();
    c.proof();
    fs::write(&path, "fixed").unwrap();
    let mut state = c.state();
    state.as_object_mut().unwrap().remove("checksum");
    state["journal"][4]["evidence"]
        .as_object_mut()
        .unwrap()
        .remove("issues");
    state["checksum"] = json!(digest(state.to_string().as_bytes()));
    save(c.s.data.join("state.json"), &state);
    c.event(
        &gate,
        "approve",
        Some("incomplete_gate_evidence:missing_review"),
    );
    assert!(c.cmd(&["next"])["expected"]
        .as_array()
        .unwrap()
        .contains(&json!("invalidate")));
}

#[test]
fn test_handoff_gate_consistent() {
    let c = Case::new("test_handoff_gate_consistent", "confirmed plan", false);
    let gate = c.gate();
    assert!(c.cmd(&["handoff"])["expected"]
        .as_array()
        .unwrap()
        .contains(&json!("approve")));
    fs::remove_file(c.log(&gate)).unwrap();
    for command in ["next", "resume", "handoff"] {
        let v = c.cmd(&[command]);
        assert!(!v["expected"]
            .as_array()
            .unwrap()
            .contains(&json!("approve")));
        assert_eq!(v["instructions"]["actions"], v["expected"]);
        assert_eq!(v["instructions"]["required_roles"], json!(["orchestrator"]));
        assert_eq!(v["evidence_blockers"], json!(["invalid_artifact:test"]));
        assert_eq!(v["evidence"], "deliver-engine evidence");
    }
}
