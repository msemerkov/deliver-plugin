use super::*;
use chrono::{DateTime, SecondsFormat, Utc};
use std::time::SystemTime;

fn setup(name: &str) -> (Sandbox, Value) {
    let s = Sandbox::new();
    let mut doc = fixture(&s, name);
    let now: DateTime<Utc> = SystemTime::now().into();
    let stamp = now.to_rfc3339_opts(SecondsFormat::Secs, false);
    doc["manifest"]["measured_at"] = json!(stamp);
    doc["change"]["budget_sample"]["measured_at"] = json!(stamp);
    for file in ["root", "root-worker", "root-guardian"] {
        fs::write(s.root.join(file), doc["files"][file].as_str().unwrap()).unwrap();
    }
    fs::write(s.data.join("budget-usage.json"), document(&doc["manifest"])).unwrap();
    persist(&s, &doc["state"]);
    (s, doc)
}

fn checkpoint(name: &str) {
    let (s, doc) = setup(name);
    let path = s.data.join("state.json");
    replay(&s, &doc["rows"], 0);
    let mut expected = doc["state"].clone();
    expected
        .as_object_mut()
        .unwrap()
        .extend(doc["change"].as_object().unwrap().clone());
    assert_eq!(expected["budget_sample"]["tokens"], 30);
    let bytes = state_bytes(&expected);
    assert_eq!(
        fs::read_to_string(&path).unwrap(),
        std::str::from_utf8(&bytes).unwrap()
    );
    invoke(&s, &["status"], 0);
    fs::remove_file(s.data.join("budget-usage.json")).unwrap();
    replay(&s, &doc["rows"], 1);
    assert_eq!(fs::read(path).unwrap(), bytes);
}
#[test]
fn active() {
    checkpoint("active")
}
#[test]
fn pause() {
    checkpoint("pause")
}
#[test]
fn missing_arguments_do_not_checkpoint_usage() {
    let (s, _) = setup("active");
    let path = s.data.join("state.json");
    let original = fs::read(&path).unwrap();
    for (args, missing) in [
        (&["read"][..], "--consumer, paths"),
        (&["read", "product"], "--consumer"),
        (&["read", "--consumer", "x"], "paths"),
    ] {
        let out = bounded::output(
            s.command(args)
                .env_remove("DELIVER_SESSION_ID")
                .env("CODEX_THREAD_ID", "root"),
            10,
        );
        assert_eq!(out.status.code(), Some(2));
        assert!(out.stdout.is_empty());
        assert_eq!(
            std::str::from_utf8(&out.stderr)
                .unwrap()
                .lines()
                .last()
                .unwrap(),
            format!("deliver-engine read: error: the following arguments are required: {missing}")
        );
        assert_eq!(fs::read(&path).unwrap(), original);
    }
}
