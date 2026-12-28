//! Offline replay of maintenance_contract.py. Watchdog answers come from 2.8.
#![cfg(not(feature = "legacy-compat"))]

mod common;
#[path = "alerts/harness.rs"]
mod harness;
use harness::{digest, stub, Alerts, FLOW};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    ffi::CString,
    fs::{self, File},
    io::{BufRead, BufReader},
    os::unix::{
        fs::{symlink, FileTypeExt},
        io::AsRawFd,
    },
    path::{Path, PathBuf},
    process::{Child, Stdio},
    sync::mpsc,
    thread,
    time::{Duration, Instant, SystemTime},
};
const ACTIVE: &[u8] = b"active\x00";
const LOCAL: &[&str] = &["watchdog", "--local-only"];
const PRUNE: &[&str] = &["prune-logs"];

fn fixture() -> Alerts {
    let mut f = Alerts::new(include_str!("fixtures/maintenance/results.json"));
    f.dry_run = true;
    fs::create_dir_all(f.folder()).unwrap();
    fs::write(f.active(), ACTIVE).unwrap();
    f.save();
    f
}

impl Alerts {
    fn logs(&self) -> PathBuf {
        self.s.data.join("checks").join(FLOW)
    }
    fn folder(&self) -> PathBuf {
        self.logs().join("0/1")
    }
    fn active(&self) -> PathBuf {
        self.folder().join("test.log")
    }
    fn bytes(&self) -> Vec<u8> {
        fs::read(self.s.data.join("state.json")).unwrap()
    }
    fn update(&mut self, step: &str, days: i64) {
        self.state["step"] = json!(step);
        self.state["journal"][2]["next_step"] = json!(step);
        self.state["journal"][2]["at"] =
            json!((chrono::DateTime::<chrono::Utc>::from(SystemTime::now())
                - chrono::Duration::days(days)
                - chrono::Duration::seconds(4))
            .to_rfc3339());
        self.save();
    }
    fn check(&self, args: &[&str], status: &str, expected: Value) {
        let before = self.bytes();
        let code = i32::from(expected["accepted"] == false);
        assert_eq!(self.invoke(args, status, code), expected, "{args:?}");
        self.unchanged(&before);
    }
    fn unchanged(&self, before: &[u8]) {
        assert_eq!(self.bytes(), before);
        assert_eq!(fs::read(self.active()).unwrap(), ACTIVE);
    }
    fn markers(&self, events: &[&str]) {
        let expected: BTreeSet<_> = events
            .iter()
            .map(|event| format!("notice-{}", digest(&json!([FLOW, 2, event]))))
            .collect();
        let actual: BTreeSet<_> = fs::read_dir(&self.s.data)
            .unwrap()
            .map(|e| e.unwrap().file_name().into_string().unwrap())
            .filter(|name| name.starts_with("notice-"))
            .collect();
        assert_eq!(actual, expected);
    }
    fn lock(&self) -> File {
        let file = File::open(self.s.data.join("engine.lock")).unwrap();
        // SAFETY: the live file owns this descriptor until dropped by the caller.
        assert_eq!(
            unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) },
            0
        );
        file
    }
}

fn snapshot(root: &Path) -> BTreeMap<PathBuf, Vec<u8>> {
    let mut files = BTreeMap::new();
    for entry in fs::read_dir(root).unwrap() {
        let entry = entry.unwrap();
        let kind = entry.file_type().unwrap();
        if kind.is_dir() {
            files.extend(snapshot(&entry.path()));
        } else {
            assert!(kind.is_file(), "unexpected log entry: {:?}", entry.path());
            files.insert(entry.path(), fs::read(entry.path()).unwrap());
        }
    }
    files
}

#[test]
fn test_active() {
    let mut f = fixture();
    let extra = ["test.json", "test.report", "rejected.json", "recheck.log"];
    for name in extra {
        fs::write(f.folder().join(name), "evidence").unwrap()
    }
    fs::create_dir_all(f.logs().join("1/1")).unwrap();
    fs::write(f.logs().join("1/1/build.log"), "another attempt").unwrap();
    let before = snapshot(&f.logs());
    for step in ["ci", "blocked", "gate_b", "green", "review", "publish"] {
        f.update(step, 31);
        f.check(PRUNE, "", json!({"removed":0,"reason":"active_flow"}));
        assert_eq!(snapshot(&f.logs()), before);
        f.markers(&[]);
    }
}
#[test]
fn test_invalid_end() {
    let mut f = fixture();
    f.update("aborted", 31);
    for value in ["not-a-date", "2000-01-01T10:00:00"] {
        f.state["journal"][2]["at"] = json!(value);
        f.save();
        let before = f.bytes();
        assert_eq!(f.invoke(PRUNE, "", 1)["accepted"], false);
        f.unchanged(&before);
    }
}
#[test]
fn test_retention() {
    let mut f = fixture();
    for step in ["aborted", "done"] {
        f.update(step, 29);
        f.check(
            &["prune-logs", "--compact"],
            "",
            json!({"removed":0,"reason":"retention_window"}),
        );
        f.markers(&[]);
    }
}
#[test]
fn test_expired() {
    let mut f = fixture();
    let other = f.logs().with_file_name("another").join("0/1");
    fs::create_dir_all(&other).unwrap();
    fs::write(other.join("test.log"), "other").unwrap();
    symlink(other.parent().unwrap(), f.logs().join("1")).unwrap();
    symlink(&other, f.logs().join("0/2")).unwrap();
    let folder = f.folder();
    symlink(other.join("test.log"), folder.join("build.log")).unwrap();
    let extra = f.logs().join("old/1");
    fs::create_dir_all(&extra).unwrap();
    fs::write(extra.join("test.log"), "keep").unwrap();
    let kept = ["notes.log", "test.txt", "rejected.log", "test.log.bak"];
    for name in kept {
        fs::write(folder.join(name), "keep").unwrap()
    }
    let fifo = folder.join("coverage.report");
    let path = CString::new(fifo.as_os_str().as_encoded_bytes()).unwrap();
    // SAFETY: path is a NUL-terminated string valid throughout this call.
    assert_eq!(unsafe { libc::mkfifo(path.as_ptr(), 0o600) }, 0);
    for step in ["aborted", "done"] {
        f.update(step, 30);
        let before = f.bytes();
        let owned = [
            "test.log",
            "test.json",
            "recheck.report",
            "coverage.log",
            "build.json",
            "rejected.json",
        ];
        for name in owned {
            fs::write(folder.join(name), "remove").unwrap()
        }
        for count in [owned.len(), 0] {
            assert_eq!(f.invoke(PRUNE, "", 0), json!({"removed":count}));
        }
        assert_eq!(f.bytes(), before);
        for name in owned {
            assert!(!folder.join(name).exists());
        }
        for name in kept {
            assert_eq!(fs::read(folder.join(name)).unwrap(), b"keep");
        }
        assert!(fs::symlink_metadata(&fifo).unwrap().file_type().is_fifo());
        assert!(folder.join("build.log").is_symlink());
        assert!(f.logs().join("1").is_symlink());
        assert!(f.logs().join("0/2").is_symlink());
        assert_eq!(fs::read(other.join("test.log")).unwrap(), b"other");
        assert_eq!(fs::read(extra.join("test.log")).unwrap(), b"keep");
        assert_eq!(fs::read_dir(&folder).unwrap().count(), kept.len() + 2);
    }
}
#[test]
fn test_custom_check() {
    let mut f = fixture();
    f.state["local_checks"] = json!([{"id":"quality","argv":["true"],"required":true}]);
    f.state["repository_profile"]["commands_digest"] = json!(digest(&f.state["local_checks"]));
    f.update("done", 31);
    let before = f.bytes();
    fs::remove_file(f.active()).unwrap();
    let custom = f.folder().join("quality.log");
    fs::write(&custom, "custom").unwrap();
    assert_eq!(f.invoke(PRUNE, "", 0), json!({"removed":1}));
    assert!(!custom.exists());
    assert_eq!(f.bytes(), before);
}
#[test]
fn test_linked_root() {
    let mut f = fixture();
    f.update("done", 31);
    let moved = f.logs().with_file_name("active");
    fs::rename(f.logs(), &moved).unwrap();
    symlink(moved, f.logs()).unwrap();
    f.check(PRUNE, "", f.expected["linked_root"].clone());
    f.markers(&[]);
}
#[test]
fn test_damaged_state() {
    let mut f = fixture();
    f.update("done", 31);
    f.state["checksum"] = json!("0".repeat(64));
    fs::write(f.s.data.join("state.json"), f.state.to_string()).unwrap();
    f.check(
        PRUNE,
        "",
        json!({"accepted":false,"reason":"state_checksum_mismatch"}),
    );
    f.markers(&[]);
    f.check(&["watchdog"], "", f.expected["damaged"].clone());
    f.markers(&[]);
}
#[test]
fn test_shadow() {
    let f = fixture();
    for (cmd, key) in [
        ("prune-logs", "shadow_prune"),
        ("watchdog", "shadow_watchdog"),
    ] {
        f.check(&["--shadow", cmd], "", f.expected[key].clone());
        f.markers(&[]);
    }
}
#[test]
fn test_thresholds() {
    let f = fixture();
    f.check(
        &["watchdog", "--minutes", "0"],
        "",
        f.expected["threshold"].clone(),
    );
    f.markers(&[]);
    f.check(
        &["watchdog", "--interval", "9"],
        "",
        f.expected["interval"].clone(),
    );
    f.markers(&[]);
}
fn local(emitted: bool) -> Value {
    json!({"stalled":[{"branch":"feature/demo","minutes":44640,"emitted":emitted}],"errors":[]})
}
#[test]
fn test_local() {
    let f = fixture();
    for emitted in [true, false] {
        f.check(
            &["watchdog", "--local-only", "--minutes=44640"],
            "",
            local(emitted),
        );
        f.markers(&["stalled"]);
    }
}
#[test]
fn test_excluded() {
    let mut f = fixture();
    let original = f.state.clone();
    for case in [
        "recent",
        "disabled",
        "fixture",
        "blocked",
        "gate_a",
        "gate_b",
        "gate_contract",
        "gate_spike",
        "aborted",
        "done",
    ] {
        f.state = original.clone();
        let step = match case {
            "recent" => "ci",
            "disabled" => {
                f.state["config"]["notifications"] = json!(false);
                "ci"
            }
            "fixture" => {
                f.state["data_class"] = json!("fixture");
                "ci"
            }
            "gate_a" | "gate_spike" | "gate_contract" => {
                f.state["class"] = json!("major");
                f.state["route"] = json!(match case {
                    "gate_a" => "spec",
                    "gate_spike" => "prototype-first",
                    _ => "contract-first",
                });
                case
            }
            _ => case,
        };
        f.update(step, if case == "recent" { 0 } else { 31 });
        f.check(LOCAL, "", json!({"stalled":[],"errors":[]}));
        f.markers(&[]);
    }
}
#[test]
fn test_candidate() {
    let mut f = fixture();
    f.state["config"]["required_checks"] = json!([]);
    f.save();
    f.check(&["watchdog"], "SUCCESS", f.expected["candidate"].clone());
    f.markers(&["stalled", "drift"]);
}
#[test]
fn test_drift() {
    let f = fixture();
    let mut expected = f.expected["drift"].clone();
    for emitted in [true, false] {
        expected["stalled"][0]["emitted"] = json!(emitted);
        expected["github"]["flows"][0]["emitted"] = json!(emitted);
        f.check(&["watchdog", "--compact"], "FAILURE", expected.clone());
        f.markers(&["stalled", "drift"]);
    }
}
#[test]
fn test_no_drift() {
    let mut f = fixture();
    f.state["ci_status"] = json!("success");
    f.state["pr_status"] = json!("open");
    f.state["delivery_status"] = json!("awaiting_merge");
    f.update("done", 31);
    f.check(&["watchdog"], "SUCCESS", f.expected["no_drift"].clone());
    f.markers(&[]);
}
#[test]
fn test_disabled_drift() {
    let mut f = fixture();
    for enabled in [false, true] {
        f.state["config"]["notifications"] = json!(enabled);
        f.state["data_class"] = json!(if enabled { "fixture" } else { "live" });
        f.save();
        f.check(&["watchdog"], "PENDING", f.expected["disabled"].clone());
        f.markers(&[]);
    }
}
#[test]
fn test_forge_error() {
    let f = fixture();
    f.check(&["watchdog"], "STALE", f.expected["forge_error"].clone());
    f.markers(&["stalled"]);
}
#[test]
fn test_busy() {
    let f = fixture();
    let _lock = f.lock();
    let mut expected = local(true);
    expected["github"] =
        json!({"dry_run":true,"flows":[],"errors":[{"reason":"busy","worktree":f.s.wt}]});
    f.check(&["watchdog"], "", expected);
    f.markers(&["stalled"]);
}
#[test]
fn test_failed_notice_retried() {
    let mut f = fixture();
    f.dry_run = false;
    stub(&f.s, "osascript", "#!/bin/sh\nexec /bin/sleep 6\n");
    f.check(LOCAL, "", local(false));
    f.markers(&[]);
    stub(&f.s, "osascript", "#!/bin/sh\nexit 0\n");
    f.check(LOCAL, "", local(true));
    f.markers(&["stalled"]);
}

struct Guard(Child);
impl Drop for Guard {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}
fn child(f: &Alerts, args: &[&str]) -> Guard {
    Guard(
        f.command(args)
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap(),
    )
}
#[test]
fn test_locked_prune_reloads() {
    let mut f = fixture();
    f.update("aborted", 31);
    let lock = f.lock();
    let mut proc = child(&f, PRUNE);
    thread::sleep(Duration::from_millis(400));
    assert!(proc.0.try_wait().unwrap().is_none());
    f.update("ci", 31);
    let before = f.bytes();
    drop(lock);
    let start = Instant::now();
    while proc.0.try_wait().unwrap().is_none() {
        assert!(start.elapsed() < Duration::from_secs(10));
        thread::sleep(Duration::from_millis(20));
    }
    assert!(proc.0.wait().unwrap().success());
    let out: Value = serde_json::from_reader(proc.0.stdout.take().unwrap()).unwrap();
    assert_eq!(out, json!({"removed":0,"reason":"active_flow"}));
    f.check_dry_run();
    f.unchanged(&before);
}
#[test]
fn test_interval_concurrent() {
    let f = fixture();
    let before = f.bytes();
    let mut watchers = vec![];
    for _ in 0..2 {
        let mut proc = child(&f, &["watchdog", "--local-only", "--interval", "10"]);
        let stdout = proc.0.stdout.take().unwrap();
        let (tx, rx) = mpsc::channel();
        thread::spawn(move || {
            for line in BufReader::new(stdout).lines().take(2) {
                if tx.send(line.unwrap()).is_err() {
                    break;
                }
            }
        });
        watchers.push((proc, rx));
    }
    for expected in [[false, true], [false, false]] {
        let mut seen = vec![];
        for (_, rx) in &watchers {
            let line = rx.recv_timeout(Duration::from_secs(16)).unwrap();
            let out: Value = serde_json::from_str(&line).unwrap();
            let emitted = out["stalled"][0]["emitted"].as_bool().unwrap();
            assert_eq!(out, local(emitted));
            seen.push(emitted);
        }
        seen.sort();
        assert_eq!(seen, expected);
        f.check_dry_run();
        f.markers(&["stalled"]);
        f.unchanged(&before);
    }
}
