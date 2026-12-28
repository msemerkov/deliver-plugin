//! Offline replay of alerts_contract.py. Only Git, POSIX recorder stubs and
//! the native binary run. Expected JSON and text are frozen from 2.8.0.
#![cfg(not(feature = "legacy-compat"))]

mod common;
#[path = "alerts/harness.rs"]
mod harness;
use common::Sandbox;
use harness::{digest, stub, trace, Alerts, FLOW, RECEIVER};
use serde_json::{json, Value};
use std::fs;

const EVENT: &[&str] = &[
    "--compact",
    "event",
    "ci",
    "--flow",
    FLOW,
    "--rev",
    "2",
    "--id",
    "sample-2",
];
const RUN: &[&str] = &[
    "--compact",
    "run",
    "--polls",
    "1",
    "--flow",
    FLOW,
    "--rev",
    "2",
    "--id",
    "sample-2",
];
const SHIP: &[&str] = &["ship", "--flow", FLOW, "--rev", "0"];
fn fixture() -> Alerts {
    Alerts::new(include_str!("fixtures/alerts/results.json"))
}

impl Alerts {
    fn load(&self) -> Value {
        let mut state: Value =
            serde_json::from_slice(&fs::read(self.s.data.join("state.json")).unwrap()).unwrap();
        let sum = state.as_object_mut().unwrap().remove("checksum").unwrap();
        assert_eq!(sum, digest(&state));
        state
    }
    fn check(&self, args: &[&str], status: &str, key: &str, events: &[&str]) {
        self.save();
        let result = self.invoke(args, status, i32::from(key.ends_with("_error")));
        assert_eq!(result, self.expected[key]);
        self.notices(events);
    }
    fn notices(&self, events: &[&str]) {
        let state = self.load();
        let mut expected: Vec<_> = events
            .iter()
            .map(|event| {
                format!(
                    "notice-{}",
                    digest(&json!([FLOW, state["revision"], event]))
                )
            })
            .collect();
        expected.sort();
        let mut markers: Vec<_> = fs::read_dir(&self.s.data)
            .unwrap()
            .map(|e| e.unwrap().file_name().into_string().unwrap())
            .filter(|name| name.starts_with("notice-"))
            .collect();
        markers.sort();
        assert_eq!(markers, expected);
        let helper: Value =
            serde_json::from_str(include_str!("fixtures/alerts/helper.json")).unwrap();
        let mut messages = vec![];
        for event in events {
            let (title, body) = helper[event][0].as_str().unwrap().split_once(": ").unwrap();
            let ticket: String = self.state["branch"]
                .as_str()
                .unwrap()
                .chars()
                .take(80)
                .collect();
            messages.extend(apple(title, &body.replace("NO_TICKET", &ticket)));
        }
        assert_eq!(trace(&self.s, "messages"), messages);
    }
}
fn apple(title: &str, body: &str) -> Vec<String> {
    [
        "-e",
        "on run argv",
        "-e",
        "display notification (item 1 of argv) with title (item 2 of argv)",
        "-e",
        "end run",
        "--",
        body,
        title,
    ]
    .map(String::from)
    .to_vec()
}

#[test]
fn test_completed() {
    let f = fixture();
    f.check(EVENT, "SUCCESS", "success", &["completed"]);
    f.invoke(&["resume"], "", 0);
    f.notices(&["completed"]);
}

#[test]
fn test_failure() {
    fixture().check(RUN, "FAILURE", "failure", &["engine-error"]);
}

#[test]
fn test_repeated_failure() {
    let mut f = fixture();
    f.state["journal"][2]["reason"] = json!("failed");
    f.check(EVENT, "FAILURE", "repeated", &[]);
}

#[test]
fn test_ship_error() {
    fixture().check(SHIP, "", "ship_error", &["engine-error"]);
}

#[test]
fn test_watchdog() {
    fixture().check(&["watchdog"], "PENDING", "watchdog", &["stalled", "drift"]);
}

#[test]
fn test_errors() {
    let f = fixture();
    let mut args = EVENT.to_vec();
    args[6] = "0";
    f.check(&args, "", "event_error", &["engine-error"]);
    f.invoke(&args, "", 1);
    f.notices(&["engine-error"]);
}

#[test]
fn test_long_branch() {
    let mut f = fixture();
    let branch = format!("feature/{}", "я".repeat(85));
    f.s.git(&["branch", "-m", &branch]);
    f.state["branch"] = json!(branch);
    f.check(SHIP, "", "ship_error", &["engine-error"]);
}

#[test]
fn test_spawn_failure_keeps_commit() {
    let f = fixture();
    // On Linux an emulator may start successfully and only then discover a
    // missing shebang interpreter. Deny exec of the receiver itself instead:
    // a file held open for writing is still discoverable but returns ETXTBSY.
    #[cfg(target_os = "linux")]
    let writer = fs::OpenOptions::new()
        .write(true)
        .open(f.s.root.join("tools/osascript"))
        .unwrap();
    #[cfg(not(target_os = "linux"))]
    stub(&f.s, "osascript", "#!/nonexistent/desktop\n");
    let error = std::process::Command::new(f.s.root.join("tools/osascript"))
        .env_clear()
        .env("HOME", &f.s.root)
        .current_dir(&f.s.wt)
        .status()
        .expect_err("the receiver must fail to spawn, not merely exit unsuccessfully");
    #[cfg(target_os = "linux")]
    assert_eq!(error.raw_os_error(), Some(libc::ETXTBSY));
    #[cfg(not(target_os = "linux"))]
    assert_eq!(error.kind(), std::io::ErrorKind::NotFound);
    f.check(EVENT, "SUCCESS", "success", &[]);
    assert_eq!(f.load()["step"], "done");
    #[cfg(target_os = "linux")]
    drop(writer);
    stub(&f.s, "osascript", RECEIVER);
    f.invoke(&["resume"], "", 0);
    f.notices(&["completed"]);
}

#[test]
fn test_silent() {
    let mut f = fixture();
    f.state["data_class"] = json!("fixture");
    f.check(EVENT, "SUCCESS", "success", &[]);
    f.state["data_class"] = json!("live");
    f.state["config"]["notifications"] = json!(false);
    f.check(EVENT, "SUCCESS", "success", &[]);
    f.state["config"]["notifications"] = json!(true);
    f.check(RUN, "PENDING", "pending", &[]);
    for args in [["--shadow", "resume"], ["sync-ci", "--bad"]] {
        f.invoke(&args, "", 1);
    }
    f.notices(&[]);
}

#[test]
fn test_helper() {
    let s = Sandbox::new();
    stub(&s, "osascript", RECEIVER);
    let helper: Value = serde_json::from_str(include_str!("fixtures/alerts/helper.json")).unwrap();
    for (event, lines) in helper.as_object().unwrap() {
        for (i, args) in [
            vec![event.as_str()],
            vec![event, "ветка", &"тест".repeat(80)],
        ]
        .iter()
        .enumerate()
        {
            let out = harness::bounded(
                &s,
                s.command(&["notify-gate"])
                    .args(args)
                    .env("DELIVER_NOTIFY_DRY_RUN", "1"),
                10,
            );
            let invalid = matches!(event.as_str(), "" | "bad");
            assert_eq!(out.status.code(), Some(i32::from(invalid)));
            let (line, empty) = if invalid {
                (out.stderr, out.stdout)
            } else {
                (out.stdout, out.stderr)
            };
            assert!(empty.is_empty());
            assert_eq!(
                String::from_utf8(line).unwrap(),
                format!("{}\n", lines[i].as_str().unwrap())
            );
        }
    }
    assert!(trace(&s, "messages").is_empty());
}

#[test]
fn test_desktop() {
    let s = Sandbox::new();
    for name in ["osascript", "notify-send"] {
        stub(&s, name, RECEIVER);
    }
    let msg = "deliver [$(touch BAD)] — нет прогресса, проверь состояние задачи";
    let title = "Deliver — ждёт тебя";
    for tool in ["osascript", "notify-send", ""] {
        let out = harness::bounded(
            &s,
            &mut s.command(&["notify-gate", "stalled", "$(touch BAD)"]),
            10,
        );
        assert!(out.status.success());
        assert!(out.stderr.is_empty());
        assert_eq!(out.stdout, format!("{msg}\n").as_bytes());
        assert!(!s.wt.join("BAD").exists());
        if !tool.is_empty() {
            fs::remove_file(s.root.join("tools").join(tool)).unwrap()
        }
    }
    let mut messages = apple(title, msg);
    messages.extend([title.to_string(), msg.to_string()]);
    assert_eq!(trace(&s, "messages"), messages);
}
