//! Additional comparisons from read_contract.Contract. tests/cli.rs exercises
//! the native writes and next; this module checks full replies on 2.8 states.
use super::{finish, spawn, Fixture};
use serde_json::{json, Value};
use std::fs;

#[test]
fn preflight_without_state_is_read_only() {
    let f = Fixture::new();
    fs::remove_file(f.s.data.join("engine.lock")).unwrap();
    f.check("absent");
}

#[test]
fn advice_cannot_change_active_route() {
    let f = Fixture::initial();
    f.check("status");
    f.check("advice");
    f.check("status");
}

#[test]
fn snapshot_and_next() {
    let f = Fixture::initial();
    f.check("status");
    fs::write(f.s.wt.join("product"), "changed").unwrap();
    f.check("modified");
}

#[test]
fn invalid_state() {
    let f = Fixture::initial();
    let path = f.s.data.join("state.json");
    let mut invalid: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    invalid["step"] = json!("publish");
    fs::write(&path, invalid.to_string()).unwrap();
    f.check("checksum");
    let mut state = f.tape["initial"].clone();
    state["revision"] = json!(1);
    f.save("state.json", state);
    f.check("journal");
    fs::write(&path, r#"{"version":99}"#).unwrap();
    f.check("unsupported");
}

#[test]
fn replay() {
    let mut f = Fixture::initial();
    fs::write(f.s.wt.join("product"), "fixed").unwrap();
    let flow = f.tape["initial"]["flow_id"].as_str().unwrap().to_owned();
    let event = |kind: &str, id: &str, reason: Option<&str>| {
        let reply = finish(
            spawn(
                &mut f
                    .s
                    .command(&["event", kind, "--flow", &flow, "--rev", "0", "--id", id]),
            ),
            30,
        );
        assert_eq!(
            reply.status.code(),
            Some(i32::from(reason.is_some())),
            "{reply:?}"
        );
        if let Some(reason) = reason {
            let error: Value = serde_json::from_slice(&reply.stderr).unwrap();
            assert_eq!(error["reason"], reason);
        }
    };
    let before = std::time::SystemTime::now();
    event("implement", "implement-1", None);
    // Compare the entire new row including its timestamp against the journal.
    let path = f.s.data.join("state.json");
    let state: Value = serde_json::from_slice(&fs::read(path).unwrap()).unwrap();
    let at = chrono::DateTime::parse_from_rfc3339(state["journal"][1]["at"].as_str().unwrap())
        .unwrap()
        .timestamp();
    let seconds = |t: std::time::SystemTime| {
        t.duration_since(std::time::UNIX_EPOCH).unwrap().as_secs() as i64
    };
    assert!((seconds(before)..=seconds(std::time::SystemTime::now())).contains(&at));
    f.tape["calls"]["replayed"][2]["journal"][1]["at"] = state["journal"][1]["at"].clone();
    f.check("replayed");
    event("implement", "implement-1", None);
    event("abort", "implement-1", Some("conflicting_event_id"));
    event("implement", "implement-2", Some("stale_revision"));
    f.check("replayed");
}

#[test]
fn stale_approval() {
    let f = Fixture::gate();
    f.save("state.json", f.approved());
    f.check("ready");
    fs::write(f.s.wt.join("product"), "after approval").unwrap();
    f.check("stale");
}
