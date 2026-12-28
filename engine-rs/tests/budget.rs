//! Offline replay of read_contract.Budget, including the inherited 2.8 tests.
#![cfg(not(feature = "legacy-compat"))]
mod common;
#[path = "common/inventory.rs"]
mod snapshot;
#[path = "common/bounded.rs"]
mod test_bounded;
use snapshot::inventory;
#[path = "common/hash.rs"]
mod checksum;
use checksum::digest as hash;
use chrono::{DateTime, SecondsFormat, Utc};
use common::Sandbox;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File},
    io::{Read, Write},
    os::unix::io::FromRawFd,
    path::{Path, PathBuf},
    process::Command,
    thread,
    time::{Duration, Instant, SystemTime},
};

fn now() -> DateTime<Utc> {
    SystemTime::now().into()
}

fn invoke(mut command: Command, error: Option<&str>) -> Value {
    let out = test_bounded::output(&mut command, 10);
    assert_eq!(
        out.status.code(),
        Some(i32::from(error.is_some())),
        "{command:?} {out:?}"
    );
    if let Some(reason) = error {
        assert!(out.stdout.is_empty());
        let doc: Value = serde_json::from_slice(&out.stderr).unwrap();
        assert_eq!(doc["accepted"], false, "{doc}");
        assert_eq!(
            doc["reason"].as_str().unwrap().split(':').next().unwrap(),
            reason,
            "{doc}"
        );
        doc
    } else {
        assert!(out.stderr.is_empty(), "{out:?}");
        serde_json::from_slice(&out.stdout).unwrap()
    }
}

struct Budget {
    s: Sandbox,
    initial: Value,
    session: &'static str,
}

const INIT: &[&str] = &[
    "init",
    "--host",
    "codex",
    "--base",
    "main",
    "--route",
    "light",
    "--config",
    ".agents/deliver/config.json",
];

impl Budget {
    fn new(limits: Value) -> Self {
        Self::start(limits, false)
    }
    fn start(limits: Value, interactive: bool) -> Self {
        let mut b = Budget {
            s: Sandbox::new(),
            initial: Value::Null,
            session: "root",
        };
        let mut cfg =
            json!({"product":["product"],"tests":["test.py"],"test":["true"],"task_budget":limits});
        if interactive {
            cfg["main_checkout"] = json!("interactive");
        }
        fs::write(b.s.data.join("config.json"), cfg.to_string()).unwrap();
        b.initial = b.cmd(INIT);
        assert_eq!(b.initial["revision"], 0);
        assert_eq!(b.initial["step"], "implement");
        b
    }
    fn flow(&self) -> &str {
        self.initial["flow_id"].as_str().unwrap()
    }
    fn command(&self, args: &[&str]) -> Command {
        let mut cmd = self.s.command(args);
        cmd.env("CODEX_THREAD_ID", self.session);
        cmd
    }
    fn cmd(&self, args: &[&str]) -> Value {
        invoke(self.command(args), None)
    }
    fn reject(&self, args: &[&str], why: &str) {
        invoke(self.command(args), Some(why));
    }
    fn blocked(&self) {
        self.reject(
            &[
                "event",
                "implement",
                "--flow",
                self.flow(),
                "--rev",
                "0",
                "--id",
                "blocked",
            ],
            "task_budget_paused",
        );
    }
    fn state(&self) -> Value {
        serde_json::from_slice(&fs::read(self.s.data.join("state.json")).unwrap()).unwrap()
    }
    fn persist(&self, mut v: Value) {
        v.as_object_mut().unwrap().remove("checksum");
        v["checksum"] = json!(hash(&v));
        fs::write(self.s.data.join("state.json"), v.to_string()).unwrap();
    }
    fn manifest(&self) -> PathBuf {
        self.s.data.join("budget-usage.json")
    }

    // Rollout paths are intentionally repeated. Count each response exactly once.
    fn usage(&self, sid: &str, prices: bool) -> Value {
        let now = now().to_rfc3339_opts(SecondsFormat::Micros, false);
        let mut doc: Value = if self.manifest().exists() {
            serde_json::from_slice(&fs::read(self.manifest()).unwrap()).unwrap()
        } else {
            json!({"flow_id":self.flow(),"rollouts":[],"turns":{},"cost_usd":{}})
        };
        doc["measured_at"] = json!(now);
        doc["turns"][sid] = json!(["turn"]);
        let mut paths = Vec::new();
        for suffix in ["", "-worker", "-guardian"] {
            let name = format!("{sid}{suffix}");
            let path = self.s.root.join(&name);
            let meta = json!({"type":"session_meta","payload":{"id":name,"parent_thread_id":(!suffix.is_empty()).then_some(sid)}});
            let mut record = json!({"type":"token_usage_record","timestamp":now,"payload":{
               "thread_id":name,"session_id":sid,"root_turn_id":"turn","response_id":name,
               "usage":{"input_tokens":8,"cached_input_tokens":6,"output_tokens":2,"reasoning_output_tokens":1}
            }});
            if suffix == "-guardian" {
                record["payload"]["model"] = json!("codex-auto-review");
            }
            fs::write(&path, format!("{meta}\n{record}\n")).unwrap();
            paths.push(json!(path));
            if prices {
                doc["cost_usd"][name] = json!(0.1);
            }
        }
        let rollouts = doc["rollouts"].as_array_mut().unwrap();
        rollouts.extend_from_slice(&paths);
        rollouts.extend(paths);
        fs::write(self.manifest(), doc.to_string()).unwrap();
        doc
    }

    // Complete replies recorded on deliver--v2.8.0. Derive all variable fields
    // from the fixture, never from the output being checked.
    fn read(&self, key: &str, args: &[&str]) -> Value {
        let mut views: Value =
            serde_json::from_str(include_str!("fixtures/budget/reads.json")).unwrap();
        let mut expected = views[key].take();
        let state = self.state();
        let head = self.s.git(&["rev-parse", "HEAD"]);
        if expected.get("flow_id").is_some() {
            expected["flow_id"] = json!(self.flow());
        }
        if expected.get("diff_base").is_some() {
            expected["diff_base"] = json!(head);
        }
        if expected.get("plugin_version").is_some() {
            expected["plugin_version"] = json!(env!("CARGO_PKG_VERSION"));
        }
        if key == "status" {
            expected["before"]["head"] = json!(head);
            expected["main_before"]["head"] = json!(head);
            expected["worktree"] = json!(self.s.wt);
            expected["main"] = json!(self.s.main);
            expected["journal"][0]["at"] = state["journal"][0]["at"].clone();
            expected["journal"][0]["request"] = json!(hash(&json!({
                "command":"init","shadow":false,"config":INIT.last().unwrap(),"route":"light","klass":null,
                "order":"code-first","base":"main","diff_base":null,"host":"codex","data_class":"live","forge":null
            })));
            expected["fingerprint_cache"] = json!(format!(
                "{:x}",
                Sha256::digest(fs::read(self.s.data.join("fingerprints.bin")).unwrap())
            ));
        }
        if key == "preflight" {
            let binary = Path::new(env!("CARGO_BIN_EXE_deliver-engine"))
                .canonicalize()
                .unwrap();
            let plugin = binary
                .ancestors()
                .find(|p| p.ends_with("engine-rs"))
                .and_then(Path::parent)
                .unwrap_or(Path::new(""));
            let doc: Value = serde_json::from_slice(&fs::read(self.manifest()).unwrap()).unwrap();
            expected["task_budget"]["measured_at"] = doc["measured_at"].clone();
            expected["instructions"]["path"] =
                json!(plugin.join("skills/deliver/references/work.md"));
        }
        let before = inventory(&self.s.root);
        let start = DateTime::parse_from_rfc3339(state["journal"][0]["at"].as_str().unwrap())
            .unwrap()
            .with_timezone(&Utc);
        let min = (now() - start).num_seconds();
        let reply = invoke(
            self.command(args),
            (expected["accepted"] == false).then_some("task_budget_paused"),
        );
        let max = (now() - start).num_seconds();
        assert_eq!(inventory(&self.s.root), before, "{args:?}");
        if expected.get("task_budget").is_some() {
            let elapsed = reply["task_budget"]["used"]["seconds"].as_i64().unwrap();
            assert!(
                (min..=max + 1).contains(&elapsed),
                "{elapsed} outside {min}..={max}+1"
            );
            expected["task_budget"]["used"]["seconds"] = json!(elapsed);
        }
        assert_eq!(reply, expected, "{args:?}");
        reply
    }
}

#[test]
fn budget_read_budget() {
    let b = Budget::new(json!({"tokens":10}));
    b.read("status", &["status"]);
    b.read("compact", &["--compact", "status"]);
    b.read("evidence", &["evidence"]);
    b.read("paused", &["preflight"]);
}

#[test]
fn budget_preflight_does_not_checkpoint() {
    let b = Budget::new(json!({"tokens":50}));
    b.usage("root", true);
    let path = b.s.data.join("state.json");
    let before = fs::read(&path).unwrap();
    b.read("preflight", &["preflight"]);
    assert_eq!(fs::read(&path).unwrap(), before);
    b.usage("other", true);
    b.read("exceeded", &["preflight"]);
    assert_eq!(fs::read(&path).unwrap(), before);
}

#[test]
fn budget_seconds() {
    let b = Budget::new(json!({"seconds":1}));
    thread::sleep(Duration::from_millis(1050));
    for cmd in ["next", "resume"] {
        let view = b.cmd(&[cmd, "--compact"]);
        assert_eq!(view["task_budget"]["reached"], json!(["seconds"]));
        assert_eq!(view["instructions"]["actions"], json!(["abort"]));
        assert_eq!(view["instructions"]["required_roles"], json!(["operator"]));
        assert_eq!(view["instructions"]["section"], "Task budget");
    }
    b.read("elapsed", &["status", "--compact"]);
    b.blocked();
    b.reject(&["handoff"], "task_budget_paused");
    b.read("timeout", &["preflight"]);
    b.reject(
        &["read", "--consumer", "x", "product"],
        "task_budget_paused",
    );
    assert_eq!(
        b.cmd(&[
            "event",
            "abort",
            "--flow",
            b.flow(),
            "--rev",
            "0",
            "--id",
            "abort"
        ])["step"],
        "aborted"
    );
}

#[test]
fn budget_resume_requires_sessions_even_before_first_checkpoint() {
    rebind(|b| b.cmd(&["resume"]));
}
fn rebind(mut resume: impl FnMut(&Budget) -> Value) {
    let mut b = Budget::new(json!({"tokens":25}));
    b.usage("root", true);
    assert_eq!(b.cmd(&["next"])["task_budget"]["paused"], true);
    b.session = "other";
    let complete = b.usage("other", true);
    let mut partial = complete.clone();
    partial["turns"] = json!({"other":["turn"]});
    partial["rollouts"] = json!([b.s.root.join("other")]);
    fs::write(b.manifest(), partial.to_string()).unwrap();
    let budget = &resume(&b)["task_budget"];
    assert_eq!(budget["paused"], true);
    assert_eq!(budget["usage_issue"], "missing_session");
    b.blocked();
    fs::write(b.manifest(), complete.to_string()).unwrap();
    let restored = &resume(&b)["task_budget"];
    assert_eq!(restored["used"]["tokens"], 60);
    assert_eq!(restored["reached"], json!(["tokens"]));
}

#[test]
fn budget_resume_new_metered_session_before_review_main() {
    before_review(|b| b.cmd(&["resume"]));
}
fn before_review(mut resume: impl FnMut(&Budget) -> Value) {
    let mut b = Budget::start(json!({"tokens":100}), true);
    b.usage("root", true);
    fs::write(b.s.main.join("product"), "private change").unwrap();
    b.session = "other";
    assert_eq!(
        b.cmd(&["next"])["task_budget"]["usage_issue"],
        "resume_required"
    );
    assert_eq!(resume(&b)["task_budget"]["paused"], true);
    b.usage("other", true);
    let restored = b.cmd(&["next"]);
    assert_eq!(restored["task_budget"]["used"]["tokens"], 60);
    assert_eq!(restored["reason"], "main_confirmation_required");
    b.reject(
        &["review-main", "--flow", b.flow(), "--rev", "0"],
        "operator_terminal_required",
    );
}

#[test]
fn budget_tokens_resume_and_missing_data() {
    missing(|b| b.cmd(&["resume"]));
}
fn missing(mut resume: impl FnMut(&Budget) -> Value) {
    let mut b = Budget::new(json!({"tokens":50}));
    assert!(b.initial["task_budget"]["unavailable"]
        .as_array()
        .unwrap()
        .contains(&json!("tokens")));
    b.blocked();
    b.usage("root", false);
    let usage = &resume(&b)["task_budget"];
    assert_eq!(usage["used"]["tokens"], 30);
    assert!(usage["unavailable"]
        .as_array()
        .unwrap()
        .contains(&json!("cost_usd")));
    assert_eq!(usage["paused"], false);
    b.session = "other";
    assert_eq!(resume(&b)["task_budget"]["paused"], true);
    b.usage("other", true);
    let usage = &resume(&b)["task_budget"];
    assert_eq!(usage["reached"], json!(["tokens"]));
    assert_eq!(usage["used"]["tokens"], 60);
    assert_eq!(
        usage["actors"]
            .as_object()
            .unwrap()
            .keys()
            .collect::<Vec<_>>(),
        ["auto_review", "main", "subagents"]
    );
    assert_eq!(usage["actors"]["main"]["cached_input_tokens"], 12);
    fs::write(b.manifest(), "{}").unwrap();
    assert_eq!(resume(&b)["task_budget"]["used"]["tokens"], 60);
    b.blocked();
}

#[test]
fn budget_cost() {
    let b = Budget::new(json!({"cost_usd":0.3}));
    b.usage("root", true);
    let usage = &b.cmd(&["next"])["task_budget"];
    assert_eq!(usage["used"]["cost_usd"], 0.3);
    assert_eq!(usage["actors"]["auto_review"]["cost_usd"], 0.1);
    assert_eq!(usage["reached"], json!(["cost_usd"]));
    b.blocked();
}

#[test]
fn budget_bad_samples_and_unrelated_usage() {
    let b = Budget::new(json!({"tokens":31,"cost_usd":1}));
    let mut doc = b.usage("root", true);
    let worker = b.s.root.join("root-worker");
    let original = fs::read_to_string(&worker).unwrap();
    let mut other: Value = serde_json::from_str(original.lines().nth(1).unwrap()).unwrap();
    other["payload"]["root_turn_id"] = json!("unrelated");
    other["payload"]["response_id"] = json!("unused");
    fs::write(&worker, format!("{original}{other}\n")).unwrap();
    let usage = &b.cmd(&["resume"])["task_budget"];
    assert_eq!(usage["paused"], false);
    assert_eq!(usage["used"]["tokens"], 30);
    other["payload"]["root_turn_id"] = json!("turn");
    other["payload"]["response_id"] = json!("root-worker");
    other["payload"]["usage"]["input_tokens"] = json!(10);
    fs::write(&worker, format!("{original}{other}\n")).unwrap();
    assert_eq!(
        b.cmd(&["next"])["task_budget"]["usage_issue"],
        "conflicting_response"
    );
    fs::write(&worker, original).unwrap();
    doc["rollouts"].as_array_mut().unwrap().truncate(1);
    fs::write(b.manifest(), doc.to_string()).unwrap();
    assert_eq!(
        b.cmd(&["resume"])["task_budget"]["usage_issue"],
        "usage_regression"
    );
    doc["measured_at"] = json!("2001-01-01T00:00:00Z");
    fs::write(b.manifest(), doc.to_string()).unwrap();
    assert_eq!(
        b.cmd(&["next"])["task_budget"]["usage_issue"],
        "missing_or_stale_sample"
    );
}

#[test]
fn budget_missing_cost_pauses() {
    let b = Budget::new(json!({"cost_usd":1}));
    b.usage("root", false);
    let usage = &b.cmd(&["next"])["task_budget"];
    assert_eq!(usage["paused"], true);
    assert_eq!(usage["used"].get("cost_usd"), Some(&Value::Null));
    assert_eq!(usage["used"]["tokens"], 30);
}

#[test]
fn budget_ci_and_publish_pause_before_external_actions() {
    let b = Budget::new(json!({"tokens":10}));
    b.usage("root", true);
    let mut state = b.state();
    state["gates"]["gate_b"] = json!("approved");
    for step in ["publish", "ci"] {
        state["step"] = json!(step);
        state["journal"][0]["next_step"] = json!(step);
        if step == "ci" {
            state["forge"] = json!("github");
            state["pushed_sha"] = state["diff_base"].clone();
            state["mr_id"] = json!("1");
        }
        b.persist(state.clone());
        b.reject(
            &["ship", "--flow", b.flow(), "--rev", "0"],
            "task_budget_paused",
        );
        if step == "ci" {
            b.reject(
                &["run", "--flow", b.flow(), "--rev", "0", "--id", "poll"],
                "task_budget_paused",
            );
            b.reject(&["reconcile"], "task_budget_paused");
        }
        assert_eq!(b.cmd(&["resume"])["reason"], "task_budget_paused");
        assert_eq!(b.state()["revision"], 0);
    }
}

#[test]
fn budget_limits_and_combined_cycles() {
    let s = Sandbox::new();
    for limits in [
        r#"{}"#,
        r#"{"usd":12}"#,
        r#"{"seconds":0}"#,
        r#"{"tokens":true}"#,
        r#"{"review_cycles":1.5}"#,
        r#"{"cost_usd":null}"#,
    ] {
        let cfg = format!(
            r#"{{"product":["product"],"tests":["test.py"],"test":["true"],"task_budget":{limits}}}"#
        );
        fs::write(s.data.join("config.json"), cfg).unwrap();
        invoke(s.command(INIT), Some("invalid_task_budget"));
        assert!(!s.data.join("state.json").exists());
    }
    // Both spellings reached Python's validator as +inf (invalid_task_budget).
    // Rust rejects non-finite numbers earlier, at the JSON boundary.
    for value in ["Infinity", "1e999"] {
        let cfg = format!(
            r#"{{"product":["product"],"tests":["test.py"],"test":["true"],"task_budget":{{"cost_usd":{value}}}}}"#
        );
        fs::write(s.data.join("config.json"), cfg).unwrap();
        invoke(s.command(INIT), Some("invalid_json"));
        assert!(!s.data.join("state.json").exists());
    }
    let b = Budget::new(json!({"review_cycles":2}));
    let mut state = b.state();
    state["cycles"] = json!({"spec_review":1,"code_review":2,"green_loop":5});
    b.persist(state);
    let usage = &b.cmd(&["next"])["task_budget"];
    assert_eq!(usage["used"]["review_cycles"], 3);
    assert_eq!(usage["paused"], true);
}

// The PTY is private to the synthetic flow. Never read or write the operator's terminal.
fn answer(mut cmd: Command, challenge: &str, reply: &str, success: bool) {
    let (mut master, mut slave) = (-1, -1);
    // SAFETY: openpty initializes both descriptors. Each is adopted exactly once.
    let (mut tty, slave) = unsafe {
        assert_eq!(
            libc::openpty(
                &mut master,
                &mut slave,
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                std::ptr::null_mut()
            ),
            0
        );
        let tty = File::from_raw_fd(master);
        let slave = File::from_raw_fd(slave);
        assert_eq!(libc::fcntl(master, libc::F_SETFL, libc::O_NONBLOCK), 0);
        (tty, slave)
    };
    let mut child = cmd
        .stdin(slave.try_clone().unwrap())
        .stderr(slave)
        .stdout(std::process::Stdio::null())
        .spawn()
        .unwrap();
    let start = Instant::now();
    let mut display = String::new();
    let mut sent = false;
    loop {
        let mut bytes = [0; 4096];
        if let Ok(n) = tty.read(&mut bytes) {
            display.push_str(&String::from_utf8_lossy(&bytes[..n]));
        }
        if !sent && display.lines().any(|s| s == challenge) {
            writeln!(tty, "{reply}").unwrap();
            sent = true;
        }
        if let Some(status) = child.try_wait().unwrap() {
            assert!(sent, "{display}");
            assert_eq!(status.code(), Some(i32::from(!success)), "{display}");
            break;
        }
        if start.elapsed() > Duration::from_secs(15) {
            let _ = child.kill();
            let _ = child.wait();
            panic!("terminal timeout {display}");
        }
        thread::sleep(Duration::from_millis(10));
    }
}

#[test]
fn budget_review_and_extension() {
    let b = Budget::new(json!({"review_cycles":1}));
    let flow = b.flow();
    fs::write(b.s.wt.join("product"), "fixed").unwrap();
    assert_eq!(
        b.cmd(&[
            "event",
            "implement",
            "--flow",
            flow,
            "--rev",
            "0",
            "--id",
            "implement"
        ])["step"],
        "tests"
    );
    fs::write(b.s.wt.join("test.py"), "pass").unwrap();
    b.cmd(&[
        "event", "tests", "--flow", flow, "--rev", "1", "--id", "tests",
    ]);
    let green = b.cmd(&["run", "--flow", flow, "--rev", "2", "--id", "green"]);
    for (role, name) in green["reports"].as_object().unwrap() {
        if role == "deliver-spec-linter" {
            continue;
        }
        let mut doc = green["report_fields"].clone();
        doc["reviewer"] = json!(role);
        doc["verdict"] = json!("NO_OBJECTIONS");
        doc["issues"] = json!([]);
        let path = Path::new(name.as_str().unwrap());
        assert!(
            path.starts_with(".agents/deliver/reports")
                && path
                    .components()
                    .all(|c| matches!(c, std::path::Component::Normal(_)))
        );
        fs::write(b.s.wt.join(path), doc.to_string()).unwrap();
    }
    let review = [
        "event",
        green["step"].as_str().unwrap(),
        "--flow",
        flow,
        "--rev",
        "3",
        "--id",
        "review",
    ];
    let gate = b.cmd(&review);
    assert_eq!(gate["step"], "gate_b");
    assert_eq!(gate["task_budget"]["reached"], json!(["review_cycles"]));
    assert_eq!(b.cmd(&review)["duplicate"], true);
    let approve = [
        "event", "approve", "--flow", flow, "--rev", "4", "--id", "approve",
    ];
    b.reject(&approve, "task_budget_paused");
    let limits = r#"{"review_cycles":2}"#;
    let extend = [
        "extend-budget",
        "--flow",
        flow,
        "--rev",
        "4",
        "--limits",
        limits,
    ];
    b.reject(&extend, "operator_terminal_required");
    let state = b.state();
    let fields = [
        "flow_id",
        "revision",
        "step",
        "host",
        "session_id",
        "snapshot",
        "spec_hash",
        "contract_hash",
        "diff_base",
        "config",
    ]
    .map(|k| &state[k]);
    let token = hash(&json!(fields))[..6].to_uppercase();
    let approval = format!("approve {token}");
    let extension = format!("extend-budget {limits} {token}");
    answer(b.command(&extend), &extension, &approval, false);
    assert_eq!(b.cmd(&["next"])["task_budget"]["paused"], true);
    answer(b.command(&extend), &extension, &extension, true);
    let after = b.cmd(&["resume"]);
    assert_eq!(after["revision"], gate["revision"]);
    assert_eq!(after["task_budget"]["used"]["review_cycles"], 1);
    assert_eq!(after["task_budget"]["paused"], false);
    assert_eq!(after["gates"]["gate_b"], "waiting");
    b.reject(&approve, "operator_terminal_required");
    b.reject(&extend, "invalid_budget_increase");
    answer(b.command(&approve), &approval, &approval, true);
    assert_eq!(b.cmd(&["next"])["step"], "publish");
}

#[path = "recovery/local.rs"]
mod recovery;
