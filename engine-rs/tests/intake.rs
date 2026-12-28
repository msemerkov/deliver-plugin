//! Init/profile contracts on private Git checkouts with immutable 2.8 expectations.
#![cfg(not(feature = "legacy-compat"))]
mod common;
#[path = "common/hash.rs"]
mod hash;
#[path = "common/bounded.rs"]
mod test_bounded;
use chrono::{DateTime, Utc};
use common::Sandbox;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File},
    io::{Read, Write},
    os::unix::{
        fs::{MetadataExt, PermissionsExt},
        io::FromRawFd,
    },
    path::Path,
    process::{Command, Output, Stdio},
    thread,
    time::{Duration, Instant, SystemTime},
};

fn write(path: impl AsRef<Path>, bytes: impl AsRef<[u8]>) {
    let path = path.as_ref();
    fs::write(path, bytes).unwrap();
    fs::set_permissions(path, fs::Permissions::from_mode(0o644)).unwrap();
}
fn parse(out: Output, code: i64) -> Value {
    assert_eq!(out.status.code(), Some(code as i32), "{out:?}");
    let bytes = if code == 0 {
        assert!(out.stderr.is_empty(), "{out:?}");
        out.stdout
    } else {
        assert!(out.stdout.is_empty(), "{out:?}");
        out.stderr
    };
    serde_json::from_slice(&bytes).unwrap()
}
fn load(path: impl AsRef<Path>) -> Value {
    serde_json::from_slice(&fs::read(path).unwrap()).unwrap()
}
fn doc(path: &Path) -> Value {
    let mut v = load(path);
    let sum = v.as_object_mut().unwrap().remove("checksum").unwrap();
    assert_eq!(sum, hash::digest(&v));
    v
}
// Reconstruct each record of snapshot_cache.key independently from Git and metadata.
fn cache(s: &Sandbox, before: &Value) -> Vec<u8> {
    let mut bytes = vec![];
    for (dir, before) in [
        (&s.wt, &before["before"]),
        (&s.main, &before["main_before"]),
    ] {
        for row in s
            .git(&["-C", dir.to_str().unwrap(), "ls-files", "--stage"])
            .lines()
        {
            let (record, name) = row.split_once('\t').unwrap();
            let path = dir.join(name);
            let meta = path.metadata().unwrap();
            let stamp = |sec: i64, nsec: i64| sec * 1_000_000_000 + nsec;
            let fields = format!(
                "{}\0{}\0{}:{}:{}:{}:{}:{}:{}",
                path.display(),
                record,
                meta.dev(),
                meta.ino(),
                meta.mode(),
                meta.len(),
                stamp(meta.ctime(), meta.ctime_nsec()),
                stamp(meta.mtime(), meta.mtime_nsec()),
                before["files"][name].as_str().unwrap()
            );
            bytes.extend_from_slice(&Sha256::digest(fields));
        }
    }
    bytes
}
fn adjust(v: &mut Value, s: &Sandbox, plugin: &Path) {
    match v {
        Value::Array(a) => a.iter_mut().for_each(|item| adjust(item, s, plugin)),
        Value::Object(o) => o.values_mut().for_each(|item| adjust(item, s, plugin)),
        Value::String(t) if t.starts_with("$ROOT/") => *v = json!(s.root.join(&t[6..])),
        Value::String(t) if t.starts_with("$PLUGIN/") => *v = json!(plugin.join(&t[8..])),
        Value::String(t) if t == "$VERSION" => *v = json!(env!("CARGO_PKG_VERSION")),
        _ => {}
    }
}

struct Intake {
    s: Sandbox,
    case: Value,
    index: usize,
    flow: Value,
    at: Option<DateTime<Utc>>,
}
impl Intake {
    fn new(name: &str) -> Self {
        let s = Sandbox::new();
        write(s.data.join("plan.md"), "approved");
        let mut cases: Value =
            serde_json::from_str(include_str!("fixtures/intake/cases.json")).unwrap();
        let mut case = cases[name].take();
        assert!(!case.is_null());
        let exe = Path::new(env!("CARGO_BIN_EXE_deliver-engine"))
            .canonicalize()
            .unwrap();
        let root = exe
            .ancestors()
            .find(|p| p.ends_with("engine-rs"))
            .and_then(Path::parent)
            .unwrap_or(Path::new(""));
        adjust(&mut case, &s, root);
        let t = Self {
            s,
            case,
            index: 0,
            flow: Value::Null,
            at: None,
        };
        t.save(json!({}));
        t
    }
    fn save(&self, changes: Value) {
        let mut config = json!({"product":["product"],"tests":["test.py"],"test":["true"]});
        config
            .as_object_mut()
            .unwrap()
            .extend(changes.as_object().unwrap().clone());
        write(self.s.data.join("config.json"), config.to_string());
    }
    fn cmd(&self, args: &[&str]) -> Command {
        let mut cmd = self.s.command(args);
        cmd.env_remove("DELIVER_SESSION_ID");
        if self.case["state"]["session_id"] == "demo" {
            cmd.env("CODEX_THREAD_ID", "demo");
        }
        cmd
    }
    fn check(&mut self) -> Value {
        let frame = &self.case["commands"][self.index];
        let args = frame[0]
            .as_array()
            .unwrap()
            .iter()
            .map(|a| a.as_str().unwrap())
            .collect::<Vec<_>>();
        let mut expected = frame[2].clone();
        self.index += 1;
        let before: DateTime<Utc> = SystemTime::now().into();
        let mut reply = parse(
            test_bounded::output(&mut self.cmd(&args), 20),
            frame[1].as_i64().unwrap(),
        );
        let after: DateTime<Utc> = SystemTime::now().into();
        if args.contains(&"init") && frame[1] == 0 {
            self.flow = reply["flow_id"].clone();
            let flow = self.flow.as_str().unwrap();
            assert!(flow.len() == 32 && flow.bytes().all(|c| matches!(c,b'0'..=b'9'|b'a'..=b'f')));
            self.at = Some(before);
        }
        if expected["flow_id"] == "$FLOW" {
            expected["flow_id"] = self.flow.clone();
        }
        if expected.get("task_budget").is_some() {
            let elapsed = reply["task_budget"]["used"]["seconds"].as_i64().unwrap();
            assert!((0..=(after - self.at.unwrap()).num_seconds() + 1).contains(&elapsed));
            reply["task_budget"]["used"]["seconds"] = json!(0);
        }
        assert_eq!(reply, expected, "{args:?}");
        reply
    }
    fn start(&mut self) {
        let s = &self.s;
        let shadow = self.case["state"]["mode"] == "shadow";
        write(s.data.join("config.json"), self.case["config"].to_string());
        self.check();
        let s = &self.s;
        let path = s
            .data
            .join(if shadow { "shadow.json" } else { "state.json" });
        let actual = doc(&path);
        let mut expected = self.case["state"].clone();
        let at = actual["journal"][0]["at"].as_str().unwrap();
        let start = DateTime::parse_from_rfc3339(at)
            .unwrap()
            .with_timezone(&Utc);
        assert!(start >= self.at.unwrap() && start <= DateTime::from(SystemTime::now()));
        expected["journal"][0]["at"] = json!(at);
        expected["flow_id"] = self.flow.clone();
        let metric = s.main.join(".git/deliver-metrics").join(format!(
            "{:x}.json",
            Sha256::digest(self.flow.as_str().unwrap())
        ));
        let mut row = self.case["metric"].clone();
        for k in ["started", "updated"] {
            row[k] = json!(at.replace('Z', "+00:00"));
        }
        assert_eq!(load(&metric), row);
        let progress = s.data.join("progress.json");
        let cachefile = s.data.join("fingerprints.bin");
        let private = |f: &Path| assert_eq!(f.metadata().unwrap().mode() & 0o777, 0o600);
        private(&path);
        private(&metric);
        if shadow {
            assert!(!progress.exists() && !cachefile.exists() && !s.data.join("reports").exists());
        } else {
            private(&progress);
            assert_eq!(
                fs::read_to_string(&progress).unwrap(),
                self.case["progress"].as_str().unwrap()
            );
            let keys = cache(s, &expected);
            assert_eq!(fs::read(cachefile).unwrap(), keys);
            expected["fingerprint_cache"] = json!(format!("{:x}", Sha256::digest(keys)));
        }
        assert_eq!(actual, expected);
        self.check();
        self.check();
        assert_eq!(doc(&path), actual);
    }
}
impl Drop for Intake {
    fn drop(&mut self) {
        if !thread::panicking() {
            assert_eq!(self.index, self.case["commands"].as_array().unwrap().len());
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
}

#[test]
fn intake_light() {
    let mut t = Intake::new("light");
    t.check();
    t.start();
    write(t.s.wt.join("product"), "first change");
    parse(
        test_bounded::output(
            &mut t.cmd(&[
                "event",
                "implement",
                "--flow",
                t.flow.as_str().unwrap(),
                "--id",
                "implementation",
                "--rev",
                "0",
            ]),
            20,
        ),
        0,
    );
    assert_eq!(t.check()["step"], "tests");
}
#[test]
fn intake_spec() {
    Intake::new("spec").start();
}
#[test]
fn intake_contract() {
    Intake::new("contract").start();
}
#[test]
fn intake_prototype() {
    Intake::new("prototype").start();
}
#[test]
fn intake_shadow() {
    Intake::new("shadow").start();
}
#[test]
fn intake_budget() {
    Intake::new("budget").start();
}

#[test]
fn intake_invalid() {
    let mut t = Intake::new("invalid");
    for change in [
        json!({"timeout":false}),
        json!({"tests":["product"]}),
        json!({"product":["../x"]}),
        json!({"product":[".agents/deliver"]}),
        json!({"test":[]}),
        json!({"task_budget":{"seconds":0}}),
        json!({"required_checks":["a","a"]}),
        json!({"labels":["-x"]}),
        json!({"unknown":true}),
        json!({"local_checks":[{"id":"test","argv":["a"],"required":true}]}),
        json!({"regression":{"id":"x","format":"pytest","path":"test.py"}}),
    ] {
        t.save(change);
        t.check();
    }
    write(t.s.data.join("config.json"), r#"{"a":1,"a":2}"#);
    t.check();
    assert!(!t.s.data.join("engine.lock").exists());
}
#[test]
fn intake_dirty_and_missing() {
    let mut t = Intake::new("dirty_and_missing");
    let plan = t.s.data.join("plan.md");
    fs::remove_file(&plan).unwrap();
    t.check();
    write(plan, "");
    write(t.s.wt.join("product"), "dirty");
    t.check();
    assert!(!t.s.data.join("state.json").exists());
}
#[test]
fn intake_bad_profile() {
    let mut t = Intake::new("bad_profile");
    for text in [
        "route: light\nroute: spec",
        "base: !!python/object:bad",
        "auto_publish: true",
        "local_checks: [1]",
        r#"sensitive_paths: ["../outside"]"#,
        r#"{"required_checks": [1]}"#,
        "test: echo",
        &format!("base: {}", "x".repeat(65536)),
    ] {
        write(t.s.wt.join(".deliver.yaml"), text);
        t.check();
    }
}
#[test]
fn intake_policy_failure() {
    let mut t = Intake::new("policy_failure");
    fs::create_dir(t.s.wt.join(".github")).unwrap();
    write(
        t.s.wt.join(".github/deliver.json"),
        r#"{"required_checks":["a","a"]}"#,
    );
    t.s.git(&["add", ".github"]);
    t.s.git(&["commit", "-m", "bad policy"]);
    t.check();
    assert!(!t.s.data.join("state.json").exists());
}

fn terminal(mut cmd: Command, plan: &Value, approve: bool) {
    let challenge = format!(
        "approve {}",
        &plan["commands_digest"].as_str().unwrap()[..12]
    );
    let (mut master, mut slave) = (-1, -1);
    // SAFETY: openpty hands ownership of both descriptors to this private test.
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
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let mut text = String::new();
    let mut sent = false;
    let start = Instant::now();
    loop {
        let mut buf = [0; 4096];
        if let Ok(n) = tty.read(&mut buf) {
            text.push_str(&String::from_utf8_lossy(&buf[..n]));
        }
        if !sent && text.lines().any(|line| line == challenge) {
            writeln!(tty, "{}", if approve { &challenge } else { "no" }).unwrap();
            sent = true;
        }
        if let Some(status) = child.try_wait().unwrap() {
            assert!(sent, "{text}");
            assert_eq!(status.code(), Some(i32::from(!approve)), "{text}");
            let shown: Value =
                serde_json::from_str(text.lines().find(|line| line.starts_with('{')).unwrap())
                    .unwrap();
            assert_eq!(&shown, plan);
            let mut result = String::new();
            child
                .stdout
                .take()
                .unwrap()
                .read_to_string(&mut result)
                .unwrap();
            if approve {
                let v: Value = serde_json::from_str(&result).unwrap();
                assert_eq!(v["approval"], "approved");
            } else {
                assert!(result.is_empty());
            }
            break;
        }
        if start.elapsed() > Duration::from_secs(10) {
            let _ = child.kill();
            let _ = child.wait();
            panic!("terminal timeout {text}");
        }
        thread::sleep(Duration::from_millis(10));
    }
}

#[test]
fn intake_profile() {
    let mut t = Intake::new("profile");
    let yaml = include_str!("fixtures/intake/profile.txt");
    write(t.s.wt.join(".deliver.yaml"), yaml);
    fs::create_dir(t.s.wt.join(".github")).unwrap();
    write(
        t.s.wt.join(".github/deliver.json"),
        r#"{"required_checks":["shared","policy"]}"#,
    );
    t.s.git(&["add", ".github", ".deliver.yaml"]);
    t.s.git(&["commit", "-m", "profile"]);
    t.save(json!({"required_checks":["shared","extra"]}));
    let plan = t.check();
    assert_eq!(
        plan["sources"]["required_checks"]["shared"],
        json!(["profile", "task", "base"])
    );
    t.check();
    t.check();
    t.check();
    for approve in [false, true] {
        terminal(
            t.cmd(&[
                "profile",
                "--approve",
                "--config",
                ".agents/deliver/config.json",
                "--diff-base",
                "HEAD",
            ]),
            &plan,
            approve,
        );
        t.check();
    }
    t.s.git(&["worktree", "add", "-b", "sibling", "../sibling", "HEAD"]);
    t.s.git(&["init", "-b", "main", "../other"]);
    write(t.s.root.join("other/.deliver.yaml"), yaml);
    t.s.git(&["-C", "../other", "add", ".deliver.yaml"]);
    t.s.git(&["-C", "../other", "commit", "-m", "profile"]);
    let reference: Value =
        serde_json::from_str(include_str!("fixtures/intake/extra.json")).unwrap();
    for (dir, expected) in [("sibling", "approved"), ("other", "required")] {
        let output = test_bounded::output(
            t.cmd(&[
                "profile",
                "--config",
                t.s.data.join("config.json").to_str().unwrap(),
            ])
            .current_dir(t.s.root.join(dir)),
            20,
        );
        let response = parse(output, 0);
        assert_eq!(response["approval"], expected);
        assert_eq!(response, reference[dir]);
    }
    t.save(json!({"test":["different"]}));
    t.check();
    t.start();
}

#[test]
fn intake_concurrent_init() {
    let s = Sandbox::new();
    write(s.data.join("plan.md"), "approved");
    write(
        s.data.join("config.json"),
        r#"{"product":["product"],"tests":["test.py"],"test":["true"]}"#,
    );
    let init = || {
        test_bounded::output(
            s.command(&[
                "init",
                "--config",
                ".agents/deliver/config.json",
                "--base",
                "main",
                "--route",
                "light",
            ])
            .env_remove("DELIVER_SESSION_ID"),
            15,
        )
    };
    let (first, second) = thread::scope(|scope| {
        let first = scope.spawn(init);
        let second = init();
        (first.join().unwrap(), second)
    });
    let (success, fail) = if first.status.success() {
        (first, second)
    } else {
        (second, first)
    };
    assert_eq!(parse(fail, 1)["reason"], "state_exists_or_wrong_mode");
    assert_eq!(
        parse(success, 0)["flow_id"],
        doc(&s.data.join("state.json"))["flow_id"]
    );
    assert_eq!(
        fs::read_dir(s.main.join(".git/deliver-metrics"))
            .unwrap()
            .filter(|e| e
                .as_ref()
                .unwrap()
                .path()
                .extension()
                .is_some_and(|x| x == "json"))
            .count(),
        1
    );
}

#[test]
fn intake_timeout_reaps_blocked_child() {
    let s = Sandbox::new();
    let result = std::panic::catch_unwind(|| {
        test_bounded::output(
            Command::new("/bin/sh")
                .env_clear()
                .env("HOME", &s.root)
                .current_dir(&s.wt)
                .args(["-c", r#"echo $$ > "$HOME/blocked.pid"; exec /bin/sleep 5"#]),
            1,
        )
    });
    let panic = result.expect_err("the blocked child ran to completion");
    assert!(panic
        .downcast_ref::<String>()
        .unwrap()
        .contains("timed out after 1s"));
    let pid: libc::pid_t = fs::read_to_string(s.root.join("blocked.pid"))
        .unwrap()
        .trim()
        .parse()
        .unwrap();
    // SAFETY: query only our child without waiting for any other process.
    assert_eq!(
        unsafe { libc::waitpid(pid, std::ptr::null_mut(), libc::WNOHANG) },
        -1
    );
    assert_eq!(
        std::io::Error::last_os_error().raw_os_error(),
        Some(libc::ECHILD)
    );
}
