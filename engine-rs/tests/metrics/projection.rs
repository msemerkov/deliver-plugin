//! Replay metrics_contract.Projection, including the inherited 2.8 subtests.
//! The five distinct successful rows come from deliver_engine.metrics.project.
use crate::projection::metrics;
use serde_json::{json, Value};

fn sample(flow: &str, seconds: u8, step: &str) -> Value {
    let event = |id: &str, time: &str, next: &str| {
        json!({
        "event_id":id,"next_step":next,"at":format!("2026-01-01T10:{time}Z"),
        "reason":"/private/token","payload":"sensitive data"})
    };
    json!({"flow_id":flow,"host":"codex","route":"light","mode":"enforce","data_class":"fixture",
           "step":step,"revision":3,"journal":[event("1","00:00","gate_b"),event("2","01:00","publish"),
           event("3",&format!("01:{seconds:02}"),step)]})
}

fn late(kind: &str, pushed: Option<Value>, evidence: Value) -> Value {
    let mut state = sample("late", 5, "ci");
    state["step"] = json!("done");
    state["revision"] = json!(4);
    if let Some(sha) = pushed {
        state["pushed_sha"] = sha;
    }
    state["journal"][2]["type"] = json!("published");
    state["journal"].as_array_mut().unwrap().push(json!({
        "event_id":"4","type":kind,"next_step":"done","at":"2026-01-02T10:01:30Z","evidence":evidence}));
    state
}

fn check(state: &Value, name: &str) {
    let expected: Value =
        serde_json::from_str(include_str!("../fixtures/metrics/projection.json")).unwrap();
    let row = metrics(state).unwrap_or_else(|e| panic!("{state}: {e}"));
    assert_eq!(row, expected[name], "{state}");
}

#[test]
fn ci_cutoff_requires_nonempty_matching_sha() {
    let sha = json!("a".repeat(40));
    let mut cases = vec![
        (None, None),
        (None, Some(sha.clone())),
        (Some(sha.clone()), None),
        (Some(sha), Some(json!("b".repeat(40)))),
    ];
    for x in [json!(""), json!("  "), Value::Null, json!(123)] {
        cases.push((Some(x.clone()), Some(x)));
    }
    for kind in ["ci", "sync_ci"] {
        for (pushed, observed) in &cases {
            let mut evidence = json!({"status":"success","completed_at":"2026-01-01T10:01:20Z"});
            if let Some(sha) = observed {
                evidence["sha"] = sha.clone();
            }
            check(&late(kind, pushed.clone(), evidence), "observed");
        }
    }
}

#[test]
fn invalid_ci_evidence_and_completion() {
    let sha = json!("a".repeat(40));
    for kind in ["ci", "sync_ci"] {
        for value in [
            Value::Null,
            json!([]),
            json!(["bad"]),
            json!({}),
            json!(true),
            json!(20),
            json!("bad"),
        ] {
            check(&late(kind, Some(sha.clone()), value), "observed");
        }
        let completed = |value: Value| {
            late(
                kind,
                Some(sha.clone()),
                json!({"status":"success","sha":sha,"completed_at":value}),
            )
        };
        for value in [
            Value::Null,
            json!([]),
            json!(["bad"]),
            json!({}),
            json!(true),
            json!(20),
            json!(""),
            json!("invalid"),
            json!("2026-01-02"),
            json!("2026-02-30T10:01:20Z"),
            json!("2026-01-01T10:01:20+00:60"),
            json!("2026-01-01X10:01:20Z"),
            json!("0001-01-01T00:00:00+01:00"),
        ] {
            check(&completed(value), "observed");
        }
        check(&completed(json!("2026-01-01T11:01:20.500+01:00")), "offset");
    }
}

#[test]
fn malformed_evidence_does_not_hide_other_events() {
    let mut state = sample("mixed", 10, "done");
    let journal = &mut state["journal"];
    journal[0]["type"] = json!("ci");
    journal[0]["evidence"] = Value::Null;
    journal[0]["reason"] = json!("check_failed");
    journal[1]["type"] = json!("sync_ci");
    journal[1]["evidence"] = json!({"status":"failed","failure_kind":"code","intervention":true});
    journal[2]["type"] = json!("published");
    journal[2]["source"] = json!("operator");
    journal[2]["evidence"] = json!([]);
    check(&state, "operator");
    state["journal"][2]["source"] = json!("engine");
    check(&state, "engine");
    state["journal"][2]["at"] = json!("broken");
    assert!(metrics(&state).is_err());
}

#[test]
fn first_event_wins() {
    let mut state = sample("duplicate", 10, "done");
    let event = &mut state["journal"][1];
    event["type"] = json!("published");
    event["source"] = json!("operator");
    event["evidence"] = json!({"intervention":true});
    let mut duplicate = event.clone();
    duplicate["at"] = json!("broken");
    duplicate["reason"] = json!("check_failed");
    state["journal"].as_array_mut().unwrap().push(duplicate);
    check(&state, "duplicate");
}
