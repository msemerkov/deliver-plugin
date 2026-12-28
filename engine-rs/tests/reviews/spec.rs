//! Spec transitions, including the writer's test-only fault injection points.
use crate::canonical::digest;
use crate::test_sandbox as common;
use serde_json::{json, Value};
use std::{
    env, fs,
    os::unix::{fs::symlink, process::ExitStatusExt},
    path::{Path, PathBuf},
    process::Command,
    time::{Duration, Instant},
};

const SPEC: &str = ".agents/deliver/spec.md";
const TWO: &[&str] = &["first.md", "second.md"];
const REVIEWER: &str = "deliver-spec-reviewer";

// Each command gets its own cwd and environment without mutating the parent.
#[test]
#[ignore = "only invoked by spec_contract in an isolated worktree"]
fn replay() {
    let args: Vec<String> =
        serde_json::from_str(&env::var("DELIVER_TEST_REQUEST").unwrap()).unwrap();
    let mut note = None;
    let result =
        crate::run(&args, &mut note).map_err(|why| crate::guidance::error(&why, false, note));
    println!(
        "SPEC {result}",
        result = serde_json::to_string(&result).unwrap()
    );
}

struct Spec {
    s: common::Sandbox,
    flow: String,
    view: Value,
    lint: PathBuf,
}
impl Spec {
    fn child(&self, name: &str, args: &[&str]) -> Command {
        let mut cmd = self.s.base(env::current_exe().unwrap().to_str().unwrap());
        cmd.args(["--ignored", "--nocapture", "--exact", name])
            .env("DELIVER_TEST_REQUEST", json!(args).to_string());
        cmd
    }
    fn call(&self, args: &[&str]) -> Result<Value, Value> {
        let out = self.child("spec_contract::replay", args).output().unwrap();
        assert!(out.status.success(), "{out:?}");
        let text = String::from_utf8(out.stdout).unwrap();
        serde_json::from_str(
            text.lines()
                .find_map(|line| line.strip_prefix("SPEC "))
                .expect("child result"),
        )
        .unwrap()
    }
    fn start(class: &str, specs: &[&str], mode: &str) -> Self {
        let mut t = Self {
            s: common::Sandbox::new(),
            flow: String::new(),
            view: Value::Null,
            lint: PathBuf::new(),
        };
        let cfg = t.s.root.join("config.json");
        fs::write(&cfg,json!({"product":["product"],"tests":["test.py"],"test":["true"],"specs":specs,"spec_mode":mode,"notifications":false}).to_string()).unwrap();
        let view = t
            .call(&[
                "init",
                "--config",
                cfg.to_str().unwrap(),
                "--route",
                "spec",
                "--class",
                class,
                "--order",
                "code-first",
                "--base",
                "main",
                "--host",
                "test",
            ])
            .unwrap();
        t.flow = view["flow_id"].as_str().unwrap().to_owned();
        for path in specs {
            fs::write(
                t.s.wt.join(path),
                include_bytes!("../../../evals/fixtures/specs/clean-small-feature.md"),
            )
            .unwrap();
        }
        t
    }
    fn bytes(&self) -> Vec<u8> {
        fs::read(self.s.data.join("state.json")).unwrap()
    }
    fn state(&self) -> Value {
        serde_json::from_slice(&self.bytes()).unwrap()
    }
    fn event<'a>(&'a self, kind: &'a str, rev: &'a str, id: &'a str) -> [&'a str; 8] {
        [
            "event", kind, "--flow", &self.flow, "--rev", rev, "--id", id,
        ]
    }
    fn submit(&mut self) {
        let rev = self.state()["revision"].to_string();
        self.view = self
            .call(&self.event("spec", &rev, &format!("s{rev}")))
            .unwrap();
        self.lint = PathBuf::from(
            self.view["reports"]["deliver-spec-linter"]
                .as_str()
                .unwrap(),
        );
    }
    fn ready() -> Self {
        let mut t = Self::start("minor", &[SPEC], "lightweight");
        t.submit();
        t
    }
    fn review(&self) -> Result<Value, Value> {
        self.call(&self.event("spec_review", "1", "s1"))
    }
    fn reject(&self) -> Value {
        let saved = self.bytes();
        let error = self.review().unwrap_err();
        assert_eq!(self.bytes(), saved);
        error
    }
    fn report(&self) -> PathBuf {
        self.s.wt.join(&self.lint)
    }
    fn check(&self, key: &str) {
        // Recorded 2.8 state deltas, complete views and reports. The request
        // includes the fresh flow ID. The report digest includes real timestamps.
        let mut state = self.state();
        let rev = &state["revision"].to_string();
        let id = format!("s{rev}");
        let args = self.event("spec_review", rev, &id);
        let request = digest(
            &json!({"command":"event","type":"spec_review","flow":self.flow,"id":id,"rev":state["revision"],"observed":null,"mr_id":null,"shadow":false}),
        );
        let case = expectation(
            &format!("{key}{rev}"),
            &crate::plugin_root().unwrap(),
            &self.flow,
            &self.s.git(&["rev-parse", "main"]),
            &request,
        );
        fs::write(self.report(), "stale").unwrap();
        let view = self.call(&args).unwrap();
        assert_eq!(view, case["result"]);
        let mut docs = vec![load(&self.report())];
        if state["config"]["specs"].as_array().unwrap().len() > 1 {
            docs.push(load(&self.report().with_extension("1.json")));
        }
        if let Some(path) = self.view["reports"][REVIEWER].as_str() {
            docs.push(load(&self.s.wt.join(path)));
        }
        let hash = digest(&json!(docs));
        for doc in &mut docs {
            assert!(crate::review::valid(doc));
            if doc["reviewer"] == "deliver-spec-linter" {
                let at = doc.as_object_mut().unwrap().remove("created_at").unwrap();
                chrono::NaiveDateTime::parse_from_str(at.as_str().unwrap(), "%Y-%m-%dT%H:%M:%SZ")
                    .unwrap();
            }
        }
        assert_eq!(json!(docs), case["docs"]);
        let actual = self.state();
        let mut last = case["last"].clone();
        last["evidence"]["reports_hash"] = json!(hash);
        last["at"] = actual["journal"].as_array().unwrap().last().unwrap()["at"].clone();
        state["journal"].as_array_mut().unwrap().push(last);
        state
            .as_object_mut()
            .unwrap()
            .extend(case["diff"].as_object().unwrap().clone());
        state.as_object_mut().unwrap().remove("checksum");
        state["checksum"] = json!(digest(&state));
        assert_eq!(state, actual);
        let saved = self.bytes();
        let report = fs::read(self.report()).unwrap();
        assert_eq!(self.call(&args).unwrap()["duplicate"], true);
        assert_eq!(saved, self.bytes());
        assert_eq!(fs::read(self.report()).unwrap(), report);
        assert_eq!(
            fs::read(self.s.main.join("product")).unwrap(),
            b"unsaved user edits"
        );
        assert_eq!(
            fs::read(self.s.main.join(".gitignore")).unwrap(),
            b".agents/\n"
        );
        assert_eq!(fs::read_dir(&self.s.main).unwrap().count(), 3);
    }
}
fn expectation(key: &str, plugin: &Path, flow: &str, base: &str, request: &str) -> Value {
    let data = include_str!("../fixtures/reviews/spec.json")
        .replace("$flow", flow)
        .replace("$version", env!("CARGO_PKG_VERSION"))
        .replace("$base", base)
        .replace("$request", request);
    let mut expected: Value = serde_json::from_str(&data).unwrap();
    let mut case = expected[key].take();
    // Keep the filesystem path literal, even if it includes fixture tokens.
    let path = &mut case["result"]["instructions"]["path"];
    let relative = path.as_str().unwrap().strip_prefix("$root/").unwrap();
    *path = json!(plugin.join(relative));
    case
}

#[test]
fn literal_installation_path() {
    let plugin = Path::new(r#"/tmp/Deliver "test"\$base-$request"#);
    let case = expectation("minor1", plugin, "flow", "base", "request");
    assert_eq!(
        case["result"]["instructions"]["path"],
        json!(plugin.join("skills/deliver/references/gates.md"))
    );
}

fn load(path: &Path) -> Value {
    serde_json::from_slice(&fs::read(path).unwrap()).unwrap()
}
#[test]
fn minor() {
    Spec::ready().check("minor");
}
#[test]
fn major() {
    let mut t = Spec::start("major", TWO, "lightweight");
    t.submit();
    let path = t.view["reports"][REVIEWER].as_str().unwrap();
    let report = t.s.wt.join(path);
    let mut doc = t.view["report_fields"].clone();
    let reject = |reason: &str| {
        assert_eq!(
            t.reject(),
            json!({"accepted":false,"reason":format!("{reason}:{path}")})
        );
    };
    assert!(!report.exists());
    reject("missing_or_invalid_report");
    fs::write(&report, "{}").unwrap();
    reject("missing_or_invalid_report");
    doc["reviewer"] = json!(REVIEWER);
    doc["revision"] = json!(0);
    doc["issues"] = json!([]);
    doc["verdict"] = json!("NO_OBJECTIONS");
    fs::write(&report, doc.to_string()).unwrap();
    reject("stale_report");
    doc["revision"] = json!(1);
    doc["verdict"] = json!("OBJECTIONS");
    doc["deviations"] = json!(["password=private"]);
    doc["issues"] = json!([{"id":"r1","source":REVIEWER,"owner":"orchestrator","severity":"MAJOR","location":"first.md","rule":"scope","summary":"missing","fix":""}]);
    fs::write(report, doc.to_string()).unwrap();
    t.check("major");
}
#[test]
fn retry_limit() {
    let mut t = Spec::start("minor", TWO, "repo-workflow");
    fs::write(t.s.wt.join(TWO[1]), "TODO").unwrap();
    for _ in 0..3 {
        t.submit();
        t.check("retry_limit");
    }
}
#[test]
fn restore_report_directory() {
    let t = Spec::ready();
    fs::remove_dir(t.report().parent().unwrap()).unwrap();
    t.review().unwrap();
    assert!(crate::review::valid(&load(&t.report())));
}
#[test]
fn invalid_mode() {
    let mut t = Spec::start("minor", &[SPEC], "unknown");
    t.submit();
    fs::write(t.report(), r#"{"verdict":"NO_OBJECTIONS"}"#).unwrap();
    assert_eq!(t.reject()["reason"], "lint_failed");
}
#[test]
fn invalid_utf8() {
    let mut t = Spec::start("minor", &[SPEC], "lightweight");
    fs::write(t.s.wt.join(SPEC), b"bad\xff").unwrap();
    t.submit();
    assert_eq!(t.reject()["reason"], "lint_failed");
}
#[test]
fn drift() {
    let t = Spec::ready();
    fs::write(t.s.wt.join(SPEC), "changed").unwrap();
    assert_eq!(
        t.reject(),
        json!({"accepted":false,"reason":"stale_spec","diagnostic":{"reason":"stale_spec","next_action":"evidence","hint":"Compare the worktree, HEAD and index with the recorded snapshot. Preserve edits and verify the scope before retrying.","evidence":"deliver-engine evidence"}})
    );
}
#[test]
fn secondary_report_symlink() {
    let mut t = Spec::start("minor", TWO, "lightweight");
    t.submit();
    let other = t.s.root.join("untouched");
    fs::write(&other, "untouched").unwrap();
    let second = t.report().with_extension("1.json");
    symlink(&other, &second).unwrap();
    assert!(t.reject()["reason"]
        .as_str()
        .unwrap()
        .contains("symlink_path"));
    assert_eq!(fs::read(&other).unwrap(), b"untouched");
    assert!(second.is_symlink());
    fs::remove_file(second).unwrap();
    t.check("secondary_report_symlink");
}
#[test]
fn interrupted_report() {
    let t = Spec::ready();
    let saved = t.bytes();
    for point in ["partial", "synced", "renamed"] {
        let out = t
            .child("storage::crash_writer", &t.event("spec_review", "1", "s1"))
            .env(
                "DELIVER_TEST_CRASH",
                format!("{}:{point}", t.lint.display()),
            )
            .output()
            .unwrap();
        assert_eq!(out.status.signal(), Some(libc::SIGKILL), "{out:?}");
        assert_eq!(saved, t.bytes());
        assert_eq!(t.report().exists(), point == "renamed");
    }
    assert!(crate::review::valid(&load(&t.report())));
    t.check("minor");
}
#[test]
#[expect(
    clippy::zombie_processes,
    reason = "waitpid reaps the child on exit and observes SIGSTOP"
)]
fn drift_during_lint() {
    let t = Spec::ready();
    let saved = t.bytes();
    let mut child = t
        .child("storage::crash_writer", &t.event("spec_review", "1", "s1"))
        .env("DELIVER_TEST_PAUSE", format!("{}:synced", t.lint.display()))
        .env("DELIVER_TEST_REJECTION", "changed_during_action")
        .stdout(std::process::Stdio::null())
        .spawn()
        .unwrap();
    let pid = child.id() as libc::pid_t;
    let start = Instant::now();
    let mut edited = false;
    loop {
        let mut status = 0;
        // SAFETY: this test owns the child. waitpid writes to a local status.
        let seen = unsafe { libc::waitpid(pid, &mut status, libc::WNOHANG | libc::WUNTRACED) };
        if seen == pid {
            if libc::WIFSTOPPED(status) {
                let edit = fs::write(t.s.wt.join(SPEC), "TODO");
                // SAFETY: the PID is still owned by the stopped child.
                if unsafe { libc::kill(pid, libc::SIGCONT) } == 0 && edit.is_ok() {
                    edited = true;
                    continue;
                }
            } else {
                assert!(edited && libc::WIFEXITED(status) && libc::WEXITSTATUS(status) == 0);
                break;
            }
        }
        if seen != 0 || start.elapsed() > Duration::from_secs(15) {
            let _ = child.kill();
            let _ = child.wait();
            panic!("failed to pause and resume the writer");
        }
        std::thread::sleep(Duration::from_millis(10));
    }
    assert_eq!(saved, t.bytes());
    assert_eq!(t.state()["gates"]["gate_a"], "pending");
}
