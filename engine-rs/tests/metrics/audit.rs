use super::{compare, reject, write, Sandbox};
use serde_json::{json, Value};

const ARGS: &[&str] = &["--token-manifest", "manifest.json"];

fn state() -> Value {
    serde_json::from_str(include_str!("../fixtures/metrics/audit.json")).unwrap()
}

fn spec() -> Value {
    json!({"states":["state"],"rollouts":["main","test","review","guardian","main"]})
}

fn rollout(s: &Sandbox, name: &str, id: &str, source: Value, second: &str, changes: Value) {
    let mut payload = json!({"response_id":id,"root_turn_id":"turn","thread_id":id,"session_id":"secret",
        "usage":{"input_tokens":100,"cached_input_tokens":60,"output_tokens":10}});
    payload
        .as_object_mut()
        .unwrap()
        .extend(changes.as_object().unwrap().clone());
    write(
        s,
        name,
        &[
            json!({"type":"session_meta","payload":{"id":id,"source":source}}),
            json!({"type":"response_item","payload":{"type":"function_call","name":"exec","arguments":"private"}}),
            json!({"type":"token_usage_record","timestamp":format!("2026-01-01T10:00:{second}Z"),"payload":payload}),
        ],
    );
}

fn subagent(path: &str) -> Value {
    json!({"subagent":{"thread_spawn":{"agent_path":path}}})
}

fn fixture() -> Sandbox {
    let s = Sandbox::new();
    write(&s, "state", &[state()]);
    write(&s, "manifest.json", &[spec()]);
    rollout(&s, "main", "secret", json!("vscode"), "05", json!({}));
    rollout(
        &s,
        "test",
        "child",
        subagent("/root/test007"),
        "09",
        json!({}),
    );
    rollout(
        &s,
        "review",
        "child2",
        subagent("/root/review007"),
        "10",
        json!({}),
    );
    rollout(
        &s,
        "guardian",
        "guard",
        json!({"subagent":{"other":"guardian"}}),
        "19",
        json!({}),
    );
    s
}

#[test]
fn exact_import() {
    let result = compare(&fixture(), ARGS, "exact_import", 0);
    for marker in ["private", "secret"] {
        assert!(!result.to_string().contains(marker));
    }
    let audit = &result["token_audit"];
    assert_eq!(audit["totals"]["total_tokens"], 440);
    assert_eq!(audit["flows"][0]["tools"]["exec"]["calls"], 4);
    assert_eq!(audit["flows"][0]["stages"]["ci"]["calls"], 2);
}

#[test]
fn parse_timestamps_and_other_session() {
    let s = fixture();
    rollout(&s, "test", "child", json!("vscode"), "20.846", json!({}));
    rollout(
        &s,
        "review",
        "child2",
        json!("vscode"),
        "11",
        json!({"session_id":"other"}),
    );
    assert_eq!(
        compare(&s, ARGS, "parse_timestamps_and_other_session", 0)["token_audit"]["totals"]
            ["calls"],
        2
    );
}

#[test]
fn conflict() {
    let s = fixture();
    rollout(
        &s,
        "test",
        "child",
        json!("vscode"),
        "10",
        json!({"response_id":"secret"}),
    );
    reject(&s, ARGS, "conflicting response_id");
}

#[test]
fn turn_mismatch_and_invalid_counters() {
    let s = fixture();
    rollout(
        &s,
        "guardian",
        "guard",
        json!({"subagent":{"other":"guardian"}}),
        "15",
        json!({"root_turn_id":"other"}),
    );
    reject(&s, ARGS, "unbound Codex usage");
    rollout(
        &s,
        "guardian",
        "guard",
        json!("vscode"),
        "15",
        json!({"usage":{"input_tokens":100,"cached_input_tokens":101,"output_tokens":10}}),
    );
    reject(&s, ARGS, "invalid token counters");
}

#[test]
fn compare_like_for_like() {
    let s = fixture();
    let mut manifest = spec();
    manifest["states"]
        .as_array_mut()
        .unwrap()
        .push(json!("old"));
    manifest["rollouts"]
        .as_array_mut()
        .unwrap()
        .push(json!("earlier"));
    write(&s, "manifest.json", &[manifest]);
    let mut prior = state();
    prior["plugin_version"] = json!("2.3.0");
    prior["session_id"] = json!("earlier");
    prior["flow_id"] = json!("old");
    rollout(
        &s,
        "earlier",
        "earlier",
        json!("vscode"),
        "02",
        json!({"session_id":"earlier"}),
    );
    write(&s, "old", &[prior.clone()]);
    let result = compare(&s, ARGS, "compare_like_for_like", 0);
    let current = result["token_audit"]["versions"]
        .as_array()
        .unwrap()
        .last()
        .unwrap();
    assert_eq!(current["baseline"], "2.3.0");
    assert_eq!(
        current["mean_change_percent"]["total_tokens"].as_f64(),
        Some(300.0)
    );
    let mut light = prior.clone();
    light["route"] = json!("light");
    write(&s, "old", &[light]);
    let separate = compare(&s, ARGS, "compare_like_for_like", 1);
    assert!(separate["token_audit"]["versions"]
        .as_array()
        .unwrap()
        .iter()
        .all(|v| v.get("baseline").is_none()));
    prior["session_id"] = json!("secret");
    write(&s, "old", &[prior]);
    reject(&s, ARGS, "overlapping flow windows");
}

#[test]
fn manifest_filter_and_conflicts() {
    let s = fixture();
    let filtered = compare(
        &s,
        &[ARGS, &["--until", "2026-01-01"]].concat(),
        "manifest_filter_and_conflicts",
        0,
    );
    assert_eq!(filtered["token_audit"]["flows"], json!([]));
    reject(
        &s,
        &[ARGS, &["--usage", "missing"]].concat(),
        "use --token-manifest separately",
    );
    let mut duplicate = spec();
    duplicate["states"] = json!(["state", "state"]);
    write(&s, "manifest.json", &[duplicate]);
    reject(&s, ARGS, "duplicate flow");
    let mut empty = spec();
    empty["rollouts"] = json!([]);
    write(&s, "manifest.json", &[empty]);
    reject(&s, ARGS, "empty token manifest");
}

#[test]
fn end_boundary_and_unknown_role() {
    let s = fixture();
    rollout(
        &s,
        "test",
        "child",
        subagent("/root/private"),
        "20",
        json!({}),
    );
    rollout(&s, "review", "child2", json!("vscode"), "21", json!({}));
    let result = compare(&s, ARGS, "end_boundary_and_unknown_role", 0);
    let audit = &result["token_audit"];
    assert_eq!(audit["roles"]["subagent_other"]["calls"], 1);
    assert_eq!(audit["totals"]["calls"], 3);
    assert!(!result.to_string().contains("private"));
}

#[test]
fn chronology() {
    let s = fixture();
    let mut invalid = state();
    invalid["journal"][1]["at"] = json!("2026-01-01T11:00:00Z");
    write(&s, "state", &[invalid]);
    reject(&s, ARGS, "invalid journal chronology");
}
