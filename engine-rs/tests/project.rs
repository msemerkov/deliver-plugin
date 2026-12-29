//! Replay the project-side JUnit responses on the native engine.
#[path = "common/bounded.rs"]
mod bounded;
mod common;
#[path = "checks/flow.rs"]
mod flow;
#[path = "common/hash.rs"]
mod hash;
#[path = "checks/tape.rs"]
mod tape;

#[test]
fn test_migrated_project() {
    let f = tape::replay(
        include_str!("fixtures/project/test_migrated_project.json"),
        "5477fecb1d4a80a6ec962735d63838e8f7ecebd2643d515d5fceb74074457344",
        7,
        &[
            "report_missing",
            "marker_missing",
            "wrong_exit",
            "report_missing",
        ],
    );
    let state = f.load();
    assert_eq!(state["step"], "review");
    let proof = f.cmd(&["evidence"]);
    let attempts = proof["attempts"].as_array().unwrap();
    assert_eq!(attempts.len(), 6);
    for attempt in &attempts[..4] {
        assert_eq!(attempt["accepted"], false);
        assert_eq!(
            attempt["checks"]["test"]["reason"],
            "expected_failure_missing"
        );
    }
    assert_eq!(attempts[4]["accepted"], true);
    assert_eq!(attempts[4]["checks"]["test"]["reason"], "expected_failure");
    assert_eq!(attempts[5]["accepted"], true);
    assert_eq!(attempts[5]["checks"]["test"]["exit"], 0);
}
