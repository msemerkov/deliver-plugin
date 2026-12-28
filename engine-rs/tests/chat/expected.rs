//! Frozen 2.8 transitions. Derive variable values from the input, never from the result.
use super::{digest, json, Gate, Value};
use sha2::{Digest, Sha256};
use std::fs;

pub(super) fn verified(t: &Gate, before: &Value, state: &Value, kind: &str) -> Value {
    let case = if before["config"]["auto_publish"] == true {
        "auto"
    } else {
        kind
    };
    let template: Value =
        serde_json::from_str(include_str!("../fixtures/chat/answers.json")).unwrap();
    let mut vector = template[case].clone();
    fn expand(v: &mut Value, s: &Value) {
        match v {
            Value::Array(a) => a.iter_mut().for_each(|v| expand(v, s)),
            Value::Object(o) => o.values_mut().for_each(|v| expand(v, s)),
            Value::String(raw) => {
                for k in [
                    "flow_id",
                    "diff_base",
                    "snapshot",
                    "spec_hash",
                    "contract_hash",
                ] {
                    *raw = raw.replace(&format!("${}", k.to_uppercase()), s[k].as_str().unwrap());
                }
                *raw = raw.replace("$VERSION", env!("CARGO_PKG_VERSION"));
                if let Some(path) = raw.strip_prefix("$PLUGIN/") {
                    *raw = crate::plugin_root()
                        .unwrap()
                        .join(path)
                        .to_str()
                        .unwrap()
                        .into();
                }
            }
            _ => (),
        }
    }
    expand(&mut vector, before);
    let patch = vector["patch"].as_object_mut().unwrap();
    let mut event = patch.remove("event").unwrap();
    event["request"] = json!(digest(
        &json!({"command":"event","type":kind,"flow":before["flow_id"],"rev":before["revision"],"id":"chat-4","observed":null,"mr_id":null,"shadow":false})
    ));
    let file = if t.host == "codex" {
        format!(".codex/sessions/2026/01/01/rollout-demo-{}.jsonl", t.sid)
    } else {
        format!(".claude/projects/demo/{}.jsonl", t.sid)
    };
    let text = fs::read_to_string(t.s.root.join(file)).unwrap();
    let row: Value = serde_json::from_str(text.lines().last().unwrap()).unwrap();
    let message = if t.host == "codex" {
        &row["payload"]["content"][0]["text"]
    } else {
        &row["message"]["content"]
    };
    event["evidence"]["receipt"] =
        json!(digest(&json!([t.host, t.sid, row["timestamp"], message])));
    if case == "auto" {
        let plan = &mut event["evidence"]["publication_plan"];
        plan["message"] = before["config"]["message"].clone();
        plan["origin_hash"] = json!(format!(
            "{:x}",
            Sha256::digest(t.s.root.join("origin.git").as_os_str().as_encoded_bytes())
        ));
    }
    let mut expected = before.clone();
    expected.as_object_mut().unwrap().extend(patch.clone());
    expected["journal"].as_array_mut().unwrap().push(event);
    let mut actual = state.clone();
    let at = actual["journal"]
        .as_array_mut()
        .unwrap()
        .last_mut()
        .unwrap()
        .as_object_mut()
        .unwrap()
        .remove("at")
        .unwrap();
    chrono::DateTime::parse_from_rfc3339(at.as_str().unwrap()).unwrap();
    assert_eq!(actual, expected);
    vector["out"].take()
}

pub(super) fn hook(message: &str) -> Value {
    json!({"hookSpecificOutput":{"hookEventName":"UserPromptSubmit","additionalContext":message}})
}
pub(super) const RETRY:&str="Deliver: no verified transition. Read deliver-engine next. If still waiting for this reply, run deliver-engine sync-chat after the host records the message.";
pub(super) const SHIP:&str="Deliver: recorded approve for gate_b. Run deliver-engine next in the linked worktree, then deliver-engine ship --flow <flow_id> --rev <revision> to publish and wait for CI now.";
