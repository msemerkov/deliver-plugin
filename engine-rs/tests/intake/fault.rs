//! Exercise interrupted init and private artifacts with test-only writer hooks.
use crate::test_crash as crash;
use crate::test_sandbox::Sandbox;
use serde_json::{json, Value};
use std::{env, fs, path::Path, process::Command};

const INIT: &[&str] = &[
    "init",
    "--config",
    ".agents/deliver/config.json",
    "--base",
    "main",
    "--route",
    "light",
];
const STATE: &str = "state.json";
const SHADOW: &str = "shadow.json";
fn setup() -> Sandbox {
    let s = Sandbox::new();
    fs::write(s.data.join("plan.md"), "approved").unwrap();
    fs::write(
        s.data.join("config.json"),
        r#"{"product":["product"],"tests":["test.py"],"test":["true"]}"#,
    )
    .unwrap();
    s
}
fn child(s: &Sandbox, name: &str, args: &[&str]) -> Command {
    let mut cmd = s.base(env::current_exe().unwrap().to_str().unwrap());
    cmd.args(["--ignored", "--nocapture", "--exact", name])
        .env_remove("DELIVER_SESSION_ID")
        .env("DELIVER_TEST_REQUEST", json!(args).to_string());
    if args.contains(&"codex") || s.data.join("budget-usage.json").exists() {
        cmd.env("CODEX_THREAD_ID", "root");
    }
    cmd
}
fn reply(s: &Sandbox, args: &[&str], ok: bool) -> Value {
    let out = crate::test_bounded::output(&mut child(s, "spec_contract::replay", args), 20);
    assert!(out.status.success(), "{out:?}");
    let text = String::from_utf8(out.stdout).unwrap();
    let doc: Value =
        serde_json::from_str(text.lines().find_map(|l| l.strip_prefix("SPEC ")).unwrap()).unwrap();
    let value = &doc[if ok { "Ok" } else { "Err" }];
    assert!(!value.is_null(), "{args:?} {doc}");
    value.clone()
}
fn kill(s: &Sandbox, file: &str, point: &str, args: &[&str]) {
    crash::kill(child(s, "storage::crash_writer", args).env(
        "DELIVER_TEST_CRASH",
        format!(".agents/deliver/{file}:{point}"),
    ));
}
fn state(path: &Path) -> Value {
    let mut doc: Value = serde_json::from_slice(&fs::read(path).unwrap()).unwrap();
    let checksum = doc.as_object_mut().unwrap().remove("checksum").unwrap();
    assert_eq!(checksum, crate::canonical::digest(&doc));
    doc
}
fn metrics(s: &Sandbox) -> std::path::PathBuf {
    s.main.join(".git/deliver-metrics")
}
fn one_metric(s: &Sandbox) {
    let rows = fs::read_dir(metrics(s))
        .unwrap()
        .filter(|e| {
            e.as_ref()
                .unwrap()
                .path()
                .extension()
                .is_some_and(|x| x == "json")
        })
        .count();
    assert_eq!(rows, 1);
}

#[test]
fn late_state_is_never_replaced() {
    let s = setup();
    for (file, prefix) in [(STATE, &[][..]), (SHADOW, &["--shadow"][..])] {
        let path = s.data.join(file);
        let bytes = br#"{"version":1,"current_step":3}"#;
        let mut cmd = child(&s, "storage::crash_writer", &[prefix, INIT].concat());
        cmd.env(
            "DELIVER_TEST_PAUSE",
            format!(".agents/deliver/{file}:synced"),
        )
        .env("DELIVER_TEST_REJECTION", "state_exists_or_wrong_mode");
        crash::edit_before_commit(&mut cmd, || fs::write(&path, bytes).unwrap());
        assert_eq!(fs::read(path).unwrap(), bytes);
        assert!(!metrics(&s).exists() && !s.data.join("progress.json").exists());
    }
}

#[test]
fn before_rename() {
    let s = setup();
    let path = s.data.join(STATE);
    for phase in ["partial", "synced"] {
        kill(&s, STATE, phase, INIT);
        assert!(!path.exists() && !metrics(&s).exists());
    }
    reply(&s, INIT, true);
    assert_eq!(state(&path)["revision"], 0);
    one_metric(&s);
}

fn repair(file: &str, point: &str) {
    let s = setup();
    let shadow = file == SHADOW;
    let prefix: &[&str] = if shadow { &["--shadow"] } else { &[] };
    let args = [prefix, INIT].concat();
    kill(&s, file, point, &args);
    let path = s.data.join(if shadow { SHADOW } else { STATE });
    let doc = state(&path);
    let original = fs::read(&path).unwrap();
    reply(&s, &[args.as_slice(), &["--host", "test"]].concat(), false);
    assert!(!metrics(&s).exists());
    assert_eq!(
        reply(&s, &args, false)["reason"],
        "state_exists_or_wrong_mode"
    );
    assert_eq!(fs::read(&path).unwrap(), original);
    let progress = s.data.join("progress.json");
    assert_ne!(progress.exists(), shadow);
    if !shadow {
        let expected: Value =
            serde_json::from_str(include_str!("../fixtures/intake/cases.json")).unwrap();
        assert_eq!(
            fs::read_to_string(progress).unwrap(),
            expected["default"]["progress"].as_str().unwrap()
        );
    }
    assert!(!path.with_extension("init-pending").exists());
    one_metric(&s);
    assert_eq!(
        reply(&s, &[prefix, &["next"]].concat(), true)["flow_id"],
        doc["flow_id"]
    );
}
#[test]
fn linked_state_repair() {
    repair(STATE, "linked");
}
#[test]
fn after_rename() {
    repair(STATE, "renamed");
}
#[test]
fn after_directory_sync() {
    repair(STATE, "committed");
}
#[test]
fn between_projections() {
    repair("progress.json", "committed");
}
#[test]
fn shadow() {
    repair(SHADOW, "committed");
}

#[test]
fn changed_revision() {
    let s = setup();
    let path = s.data.join(STATE);
    kill(&s, STATE, "committed", INIT);
    let mut doc = state(&path);
    doc["step"] = json!("tests");
    doc["revision"] = json!(1);
    let at: chrono::DateTime<chrono::Utc> = std::time::SystemTime::now().into();
    doc["journal"].as_array_mut().unwrap().push(json!({"event_id":"next","request":"test","type":"implement","step":"implement","next_step":"tests","revision":1,"source":"engine","outcome":"accepted","reason":"ok","at":at.to_rfc3339_opts(chrono::SecondsFormat::Micros,true)}));
    doc["checksum"] = json!(crate::canonical::digest(&doc));
    fs::write(&path, doc.to_string()).unwrap();
    let original = fs::read(&path).unwrap();
    reply(&s, INIT, false);
    assert!(!metrics(&s).exists());
    assert_eq!(fs::read(path).unwrap(), original);
}
#[test]
fn damaged_state() {
    let s = setup();
    let path = s.data.join(STATE);
    kill(&s, STATE, "committed", INIT);
    let mut doc: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    doc["session_id"] = json!("changed");
    let data = doc.to_string();
    fs::write(&path, &data).unwrap();
    reply(&s, INIT, false);
    assert!(!metrics(&s).exists());
    assert_eq!(fs::read_to_string(path).unwrap(), data);
}

#[test]
fn existing_document() {
    let s = setup();
    reply(&s, INIT, true);
    let original = reply(&s, &["handoff"], true);
    let path = Path::new(original["pointer"]["handoff_path"].as_str().unwrap());
    let file = path.strip_prefix(&s.data).unwrap().to_str().unwrap();
    for phase in ["partial", "synced", "renamed", "committed"] {
        kill(&s, file, phase, &["handoff", "--budget", "1"]);
        let v: Value = serde_json::from_slice(&fs::read(path).unwrap()).unwrap();
        if matches!(phase, "partial" | "synced") {
            assert_eq!(v, original);
        } else {
            assert_eq!(v["context_budget"]["limit"], 1);
            assert_eq!(v["pointer"], original["pointer"]);
        }
    }
    assert_eq!(reply(&s, &["handoff"], true), original);
}

#[test]
fn budget_checkpoint() {
    let s = setup();
    fs::write(s.data.join("config.json"),r#"{"product":["product"],"tests":["test.py"],"test":["true"],"task_budget":{"tokens":25}}"#).unwrap();
    let time: chrono::DateTime<chrono::Utc> = std::time::SystemTime::now().into();
    let stamp = time.to_rfc3339_opts(chrono::SecondsFormat::Micros, true);
    // Frozen Python 2.8 state without its optional machine-specific cache.
    let mut fixtures: Value =
        serde_json::from_str(include_str!("../fixtures/intake/extra.json")).unwrap();
    let mut initial = fixtures["checkpoint"].take();
    assert_eq!(initial["diff_base"], s.git(&["rev-parse", "HEAD"]));
    initial["worktree"] = json!(s.wt);
    initial["main"] = json!(s.main);
    initial["journal"][0]["at"] = json!(stamp);
    initial["checksum"] = json!(crate::canonical::digest(&initial));
    fs::write(s.data.join(STATE), initial.to_string()).unwrap();
    let mut paths = vec![];
    let mut costs = json!({});
    for name in ["root", "root-worker", "root-guardian"] {
        let path = s.root.join(name);
        let meta = json!({"type":"session_meta","payload":{"id":name,"parent_thread_id":(name!="root").then_some("root")}});
        let mut row = json!({"type":"token_usage_record","timestamp":stamp,"payload":{
 "thread_id":name,"session_id":"root","root_turn_id":"turn","response_id":name,
 "usage":{"input_tokens":8,"cached_input_tokens":6,"output_tokens":2,"reasoning_output_tokens":1}}});
        if name == "root-guardian" {
            row["payload"]["model"] = json!("codex-auto-review");
        }
        fs::write(&path, format!("{meta}\n{row}\n")).unwrap();
        paths.push(path);
        costs[name] = json!(0.1);
    }
    paths.extend_from_within(..);
    let usage = json!({"flow_id":initial["flow_id"],"rollouts":paths,"turns":{"root":["turn"]},"measured_at":stamp,"cost_usd":costs});
    fs::write(s.data.join("budget-usage.json"), usage.to_string()).unwrap();
    let path = s.data.join(STATE);
    let original = fs::read(&path).unwrap();
    for phase in ["partial", "synced", "renamed", "committed"] {
        kill(&s, STATE, phase, &["handoff"]);
        let current = state(&path);
        if matches!(phase, "partial" | "synced") {
            assert_eq!(fs::read(&path).unwrap(), original);
        } else {
            assert_eq!(current["budget_sample"]["tokens"], 30);
            assert_eq!(current["revision"], 0);
            fs::write(&path, &original).unwrap();
        }
    }
    reply(&s, &["handoff"], false);
    assert_eq!(state(&path)["budget_sample"]["tokens"], 30);
}
