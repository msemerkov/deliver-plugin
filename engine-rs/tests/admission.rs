//! Admission for non-engine routes, using only local event streams.
#![cfg(not(feature = "legacy-compat"))]
#[path = "common/bounded.rs"]
mod bounded;
mod common;
#[path = "admission/fixture.rs"]
mod fixture;
use common::Sandbox;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs,
    os::unix::{
        fs::{symlink, PermissionsExt},
        process::ExitStatusExt,
    },
    path::{Path, PathBuf},
    process::{Command, Output, Stdio},
    sync::{
        atomic::{AtomicBool, Ordering},
        Barrier,
    },
    thread,
    time::{Duration, Instant},
};

const CODE: &str = "deliver-code-reviewer";
const PAIR: &str = "deliver-code-reviewer,deliver-correctness-reviewer";
const REPORT: &str = ".agents/deliver/reports/assigned.json";
const SPENT: &str = "spent or unavailable job";

fn hash(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}
fn load(path: impl AsRef<Path>) -> Value {
    serde_json::from_slice(&fs::read(path).unwrap()).unwrap()
}

struct Job {
    s: Sandbox,
    export: PathBuf,
    job: PathBuf,
    launcher: PathBuf,
    marker: PathBuf,
}
impl Job {
    fn new() -> Self {
        let s = Sandbox::new();
        assert_eq!(s.git(&["status", "--porcelain"]), "");
        let export = s.root.join("export");
        fs::create_dir(&export).unwrap();
        fs::write(export.join("имя"), (0..=u8::MAX).collect::<Vec<_>>()).unwrap();
        fs::write(export.join("empty"), "").unwrap();
        let launcher = s.root.join("trusted");
        fs::write(&launcher, fixture::LAUNCHER).unwrap();
        fs::set_permissions(&launcher, fs::Permissions::from_mode(0o700)).unwrap();
        let job = s.root.join("job");
        let marker = s.root.join("launched");
        Self {
            s,
            export,
            job,
            launcher,
            marker,
        }
    }
    fn command(&self, roles: &str, cycle: u8, fail: bool) -> Command {
        let mut cmd = self.s.command(&["admit-review"]);
        cmd.arg(&self.job)
            .arg(&self.export)
            .arg(cycle.to_string())
            .arg(roles)
            .arg(&self.launcher)
            .arg("--");
        if fail {
            cmd.args(["/bin/sh", "-c", "exit 1"]);
        } else {
            cmd.args(["/bin/sh", "-ec", r#"cat >> "$1""#, "_"])
                .arg(&self.marker);
        }
        cmd
    }
    fn with_reviewer<T>(&self, case: &str, run: impl FnOnce() -> T) -> T {
        let done = AtomicBool::new(false);
        thread::scope(|scope| {
            scope.spawn(|| {
                let end = Instant::now() + Duration::from_secs(22);
                while !done.load(Ordering::Acquire) && Instant::now() < end {
                    for role in [
                        CODE,
                        "deliver-correctness-reviewer",
                        "deliver-spec-reviewer",
                    ] {
                        let dir = self.job.join(role);
                        if dir.join("ready").exists()
                            && !dir.join("stream").exists()
                            && !dir.join("abort").exists()
                            && !dir.join("stopped").exists()
                        {
                            fixture::response(&dir, case);
                        }
                    }
                    thread::sleep(Duration::from_millis(5));
                }
            });
            let result = run();
            done.store(true, Ordering::Release);
            result
        })
    }
    fn attempt(&self, case: &str, roles: &str, cycle: u8, reason: Option<&str>) -> Value {
        let mut cmd = self.command(roles, cycle, case == "consumer");
        let out = self.with_reviewer(case, || bounded::output(&mut cmd, 18));
        assert_eq!(
            out.status.code(),
            Some(i32::from(reason.is_some())),
            "{case} {out:?}"
        );
        if let Some(reason) = reason {
            assert!(out.stdout.is_empty());
            let err: Value = serde_json::from_slice(&out.stderr).unwrap();
            assert_eq!(err["accepted"], false);
            assert_eq!(err["reason"], reason, "{case} {err}");
            assert!(!self.marker.exists(), "{case}");
            err
        } else {
            assert!(out.stderr.is_empty());
            let result: Value = serde_json::from_slice(&out.stdout).unwrap();
            assert_eq!(result["accepted"], true);
            assert!(self.marker.exists());
            result
        }
    }
    fn denied(&mut self, reason: &str, cases: &str) {
        for case in cases.split_whitespace() {
            self.job = self.s.root.join(format!("job-{case}"));
            self.attempt(case, CODE, 1, Some(reason));
        }
    }
    fn spent(&self) {
        let marker = fs::read(self.job.join("spent")).unwrap();
        self.attempt("valid", CODE, 1, Some(SPENT));
        assert_eq!(fs::read(self.job.join("spent")).unwrap(), marker);
    }
}
#[test]
fn admission_spec_role() {
    let j = Job::new();
    let role = "deliver-spec-reviewer";
    j.attempt("valid", role, 1, None);
    let data = load(&j.marker);
    assert_eq!(data["reports"].as_object().unwrap().len(), 1);
    assert_eq!(data["reports"][role]["reviewer"], role);
}
#[test]
fn admission_major_collects_both_before_refusing() {
    let j = Job::new();
    j.attempt("objections", PAIR, 1, Some("objections"));
    for role in PAIR.split(',') {
        assert_eq!(load(j.job.join(format!("{role}.json")))["reviewer"], role);
    }
    assert!(!j.job.join("bundle.json").exists());
}
#[test]
fn admission_complete_once() {
    let j = Job::new();
    let result = j.attempt("valid", PAIR, 3, None);
    let bundle = load(&j.marker);
    // Python #122 fixture encoding, including sorted keys and ASCII escapes.
    let oracle: Value =
        serde_json::from_str(include_str!("fixtures/admission/snapshot.json")).unwrap();
    assert_eq!(bundle["files"], oracle["files"]);
    assert_eq!(bundle["snapshot_sha256"], oracle["snapshot_sha256"]);
    assert_eq!(bundle["reports"].as_object().unwrap().len(), 2);
    for role in PAIR.split(',') {
        let report = &bundle["reports"][role];
        assert_eq!(report["cycle"], 3);
        assert_eq!(report["job_id"], result["job_id"]);
        assert_eq!(report["snapshot_sha256"], bundle["snapshot_sha256"]);
        assert_eq!(load(j.job.join(format!("{role}.json"))), *report);
    }
    fs::remove_file(&j.marker).unwrap();
    j.spent();
}
#[test]
fn admission_parallel_claim() {
    let j = Job::new();
    let barrier = Barrier::new(2);
    let run = || {
        let mut cmd = j.command(CODE, 1, false);
        barrier.wait();
        bounded::output(&mut cmd, 18)
    };
    let (a, b) = j.with_reviewer("valid", || {
        thread::scope(|scope| {
            let first = scope.spawn(run);
            let b = run();
            (first.join().unwrap(), b)
        })
    });
    let (accepted, refused) = if a.status.success() { (a, b) } else { (b, a) };
    assert!(accepted.status.success());
    assert_eq!(refused.status.code(), Some(1));
    assert_eq!(
        serde_json::from_slice::<Value>(&refused.stderr).unwrap()["reason"],
        SPENT
    );
    let bundle = load(j.marker);
    assert_eq!(bundle["reports"].as_object().unwrap().len(), 1);
    assert_eq!(bundle["reports"][CODE]["reviewer"], CODE);
}
fn wait(path: PathBuf) -> bool {
    let end = Instant::now() + Duration::from_secs(6);
    while !path.exists() && Instant::now() < end {
        thread::sleep(Duration::from_millis(10));
    }
    path.exists()
}
#[test]
fn admission_crash_spends_job() {
    let j = Job::new();
    let mut child = j
        .command(CODE, 1, false)
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    let dir = j.job.join(CODE);
    let ready = wait(dir.join("ready"));
    let _ = child.kill();
    let status = child.wait().unwrap();
    assert!(ready);
    fs::write(dir.join("finish"), "").unwrap();
    assert_eq!(status.signal(), Some(libc::SIGKILL));
    assert!(wait(dir.join("stopped")));
    j.spent();
}
#[test]
fn admission_incomplete() {
    let j = Job::new();
    j.attempt("abort", PAIR, 1, Some("launch failed"));
    j.spent();
}
#[test]
fn admission_plan() {
    let j = Job::new();
    for roles in ["", &format!("{CODE},{CODE}"), "other"] {
        j.attempt("valid", roles, 1, Some("bad plan"));
    }
    for cycle in [0, 4] {
        j.attempt("valid", CODE, cycle, Some("bad plan"));
    }
    assert!(!j.job.exists());
}
#[test]
fn admission_verdict() {
    let mut j = Job::new();
    j.denied("objections", "objections");
    j.denied("schema", "issues");
    j.denied("invalid JSON", "duplicate");
}
#[test]
fn admission_binding() {
    let mut j = Job::new();
    j.denied("stale report", "job_id cycle reviewer snapshot_sha256");
    j.denied(
        "hook binding",
        "meta-session meta-role meta-agent silent flag",
    );
    j.denied("assignment mismatch", "agent path");
    j.denied("unexpected report path", "meta-message");
    j.denied("foreign or incomplete session", "foreign");
}
#[test]
fn admission_stream() {
    let mut j = Job::new();
    j.denied("hook refused", "refusal exit");
    j.denied("hook sequence", "skip third");
    j.denied("hook identity", "reused order");
    j.denied("incomplete CLI", "truncated failed");
}
#[test]
fn admission_evidence() {
    let mut j = Job::new();
    j.denied("report replaced", "swap meta-digest");
    j.denied("unsafe report", "hardlink");
    j.denied("unavailable report", "link missing fifo");
    j.denied("oversize report", "large");
}
#[test]
fn admission_snapshot() {
    let mut j = Job::new();
    j.denied("changed candidate", "candidate");
    j.denied("changed snapshot", "snapshot");
    symlink(j.export.join("empty"), j.export.join("link")).unwrap();
    j.denied("unsupported source entry", "source-link");
}
#[test]
fn admission_retry() {
    Job::new().attempt("retry", CODE, 1, None);
}
#[test]
fn admission_multiple_results() {
    Job::new().attempt("multi", CODE, 1, None);
}
#[test]
fn admission_consumer_failure() {
    let j = Job::new();
    j.attempt("consumer", CODE, 1, Some("consumer failed"));
    j.spent();
}
#[test]
fn admission_observer() {
    let j = Job::new();
    let report = j.s.root.join(REPORT);
    fs::create_dir_all(report.parent().unwrap()).unwrap();
    let run = |extra: Value| -> Output {
        let mut event = json!({"hook_event_name":"SubagentStop","session_id":"s","agent_id":"a","agent_type":format!("deliver:{CODE}"),"cwd":j.s.root,"last_assistant_message":format!("report_path: {REPORT}"),"stop_hook_active":false});
        event
            .as_object_mut()
            .unwrap()
            .extend(extra.as_object().unwrap().clone());
        let input = j.s.root.join("input");
        fs::write(&input, event.to_string()).unwrap();
        let mut cmd = j.s.command(&["subagent-stop", "--admission"]);
        cmd.current_dir(&j.s.root)
            .env_clear()
            .env("PATH", "/nonexistent")
            .stdin(fs::File::open(input).unwrap());
        bounded::output(&mut cmd, 5)
    };
    let refused = |result: Output| {
        assert_eq!(
            serde_json::from_slice::<Value>(&result.stdout).unwrap()["continue"],
            false
        )
    };
    assert_eq!(run(json!({})).status.code(), Some(2));
    fs::write(&report, "invalid").unwrap();
    refused(run(json!({"stop_hook_active":true})));
    fs::write(&report, r#"{"verdict":"NO_OBJECTIONS","issues":[]}"#).unwrap();
    let good = run(json!({"stop_hook_active":true}));
    assert!(good.status.success() && good.stdout.is_empty());
    assert_eq!(
        serde_json::from_slice::<Value>(&good.stderr).unwrap()["digest"],
        hash(&fs::read(report).unwrap())
    );
    assert_eq!(
        run(json!({"last_assistant_message":"other"})).status.code(),
        Some(2)
    );
    refused(run(json!({"cwd":"/"})));
}
