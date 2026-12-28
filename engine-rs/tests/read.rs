//! Read-only contracts for states and command replies recorded with Deliver 2.8.0.
//! The gate and approval delta come from one chat-hook transaction. Tests of
//! readers never grant an approval or connect to a real forge.
#![cfg(not(feature = "legacy-compat"))]

mod common;
#[path = "read/contract.rs"]
mod contract;
#[path = "common/hash.rs"]
mod hash;
#[path = "common/inventory.rs"]
mod snapshot;
use common::Sandbox;
use serde_json::{json, Value};
use snapshot::inventory;
use std::{
    fs,
    io::Read,
    os::{
        fd::AsRawFd,
        unix::fs::{symlink, PermissionsExt},
    },
    path::{Path, PathBuf},
    process::{Child, Command, Output, Stdio},
    thread,
    time::{Duration, Instant},
};

const BIN: &str = env!("CARGO_BIN_EXE_deliver-engine");
const ROOT: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/..");

fn spawn(cmd: &mut Command) -> Child {
    cmd.stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap()
}

fn finish(mut child: Child, timeout: u64) -> Output {
    fn drain(mut file: impl Read + Send + 'static) -> thread::JoinHandle<Vec<u8>> {
        thread::spawn(move || {
            let mut data = Vec::new();
            file.read_to_end(&mut data).unwrap();
            data
        })
    }
    let out = drain(child.stdout.take().unwrap());
    let err = drain(child.stderr.take().unwrap());
    let start = Instant::now();
    loop {
        if let Some(status) = child.try_wait().unwrap() {
            return Output {
                status,
                stdout: out.join().unwrap(),
                stderr: err.join().unwrap(),
            };
        }
        if start.elapsed() >= Duration::from_secs(timeout) {
            let _ = child.kill();
            child.wait().unwrap();
            panic!("reader did not finish in {timeout}s");
        }
        thread::sleep(Duration::from_millis(10));
    }
}

struct Fixture {
    s: Sandbox,
    tape: Value,
    plugin: PathBuf,
}

impl Fixture {
    fn new() -> Self {
        let s = Sandbox::new();
        let plugin = Path::new(ROOT).canonicalize().unwrap();
        let head = s.git(&["rev-parse", "HEAD"]);
        // The review seal includes a digest of GREEN, which binds the base SHA.
        // Both Git author and committer dates were frozen to the Sandbox dates
        // before recording the reference replies. Never regenerate sealed hashes.
        let mut tape: Value =
            serde_json::from_str(include_str!("fixtures/read/cases.json")).unwrap();
        assert_eq!(tape["base_commit"], head);
        expand(&mut tape, &head, &plugin, &s.root);
        fs::write(s.data.join("engine.lock"), "").unwrap();
        Self { s, tape, plugin }
    }
    fn initial() -> Self {
        let f = Self::new();
        f.save("state.json", f.tape["initial"].clone());
        f
    }
    fn gate() -> Self {
        let f = Self::new();
        fs::write(f.s.wt.join("product"), "updated").unwrap();
        for (path, text) in f.tape["files"].as_object().unwrap() {
            let dest = f.s.data.join(path);
            fs::create_dir_all(dest.parent().unwrap()).unwrap();
            fs::write(dest, text.as_str().unwrap()).unwrap();
        }
        f.save("state.json", f.tape["gate"].clone());
        f
    }
    fn approved(&self) -> Value {
        let mut state = self.tape["gate"].clone();
        for (k, v) in self.tape["approval_delta"].as_object().unwrap() {
            state[k] = v.clone();
        }
        state
    }
    fn save(&self, file: &str, mut doc: Value) {
        // Recreate the oracle's canonical ASCII JSON checksum with local paths.
        assert!(doc.get("checksum").is_none());
        doc["checksum"] = json!(hash::digest(&doc));
        fs::write(self.s.data.join(file), doc.to_string()).unwrap();
    }
    fn check(&self, key: &str) -> Value {
        let case = &self.tape["calls"][key];
        let args: Vec<_> = case[0]
            .as_array()
            .unwrap()
            .iter()
            .map(|arg| arg.as_str().unwrap())
            .collect();
        let mut cmd = self.s.command(&args);
        if key == "legacy" {
            cmd.current_dir(&self.s.main);
        }
        if key.starts_with("gh") || key.starts_with("glab") {
            cmd.env("CLAUDE_PLUGIN_ROOT", &self.plugin);
        }
        let before = inventory(&self.s.root);
        let output = finish(spawn(&mut cmd), 30);
        assert_eq!(inventory(&self.s.root), before, "{key}");
        assert_eq!(
            output.status.code(),
            Some(case[1].as_i64().unwrap() as i32),
            "{key}: {output:?}"
        );
        let bytes = if output.status.success() {
            assert!(output.stderr.is_empty(), "{output:?}");
            output.stdout
        } else {
            assert!(output.stdout.is_empty(), "{output:?}");
            output.stderr
        };
        let actual: Value = serde_json::from_slice(&bytes).unwrap();
        if args.contains(&"doctor") {
            check_doctor(&actual, &case[2]);
        } else {
            assert_eq!(actual, case[2], "{key}");
        }
        actual
    }
}

// Expand only fixture placeholders. Literal paths can contain quotes and '$'.
fn expand(doc: &mut Value, head: &str, plugin: &Path, root: &Path) {
    match doc {
        Value::Array(values) => values
            .iter_mut()
            .for_each(|v| expand(v, head, plugin, root)),
        Value::Object(map) => map.values_mut().for_each(|v| expand(v, head, plugin, root)),
        Value::String(s) => {
            if let Some(path) = s.strip_prefix("$ROOT/") {
                *doc = json!(root.join(path));
            } else if let Some(path) = s.strip_prefix("$PLUGIN/") {
                *doc = json!(plugin.join(path));
            } else if s.contains("$HEAD") {
                // Includes the serialized reviewer report in the sidecar files.
                *s = s.replace("$HEAD", head);
            }
        }
        _ => {}
    }
}

fn check_doctor(actual: &Value, old: &Value) {
    let checks = &actual["checks"];
    assert_eq!(actual["runtime"], "rust");
    assert_eq!(
        actual["local_tools"],
        checks["git"] == true && checks["engine"] == true
    );
    for name in ["python3", "python_version", "bash", "jq", "chat_hook"] {
        assert!(checks.get(name).is_none());
    }
    for name in ["forge_cli", "authentication"] {
        assert_eq!(actual.get(name), old.get(name));
    }
    let expected = &old["checks"];
    for name in [
        "git",
        "engine",
        "skill",
        "origin",
        "push_matches_origin",
        "authenticated",
        "gh",
        "glab",
        "claude_session",
        "codex_hook_registered",
        "codex_install",
    ] {
        assert_eq!(checks.get(name), expected.get(name), "{name}");
    }
    if let Some(skill) = old.get("codex_skill") {
        for name in ["reason", "status"] {
            assert_eq!(actual["codex_skill"][name], skill[name]);
        }
        assert_eq!(checks["codex_hook_trusted"], false);
    } else {
        assert_eq!(checks["claude_hooks_manifest"], false);
    }
    assert_eq!(
        actual["client_ready"],
        expected["codex_install"] == true && expected["codex_hook_registered"] == false
    );
    assert_eq!(actual["ok"], false);
    assert_eq!(
        actual["publication_ready"],
        expected["authenticated"] == true
    );
}

#[test]
fn read_six_commands() {
    let f = Fixture::initial();
    for name in [
        "doctor",
        "evidence",
        "git-check",
        "matrix",
        "preflight",
        "status",
    ] {
        f.check(name);
    }
}
#[test]
fn read_shadow() {
    let f = Fixture::initial();
    f.save("shadow.json", f.tape["shadow"].clone());
    for name in ["evidence", "git-check", "matrix", "preflight", "status"] {
        f.check(&format!("shadow-{name}"));
    }
}
#[test]
fn read_status_all() {
    let f = Fixture::initial();
    let path = f.s.main.join(".agents/deliver/state.json");
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(&path, r#"{"version":1,"current_step_name":"legacy"}"#).unwrap();
    assert_eq!(f.check("legacy")["flows"].as_array().unwrap().len(), 2);
    fs::write(&path, "invalid").unwrap();
    assert_eq!(f.check("invalid")["errors"].as_array().unwrap().len(), 1);
    fs::remove_file(&path).unwrap();
    symlink(f.s.data.join("state.json"), &path).unwrap();
    assert_eq!(f.check("link")["errors"].as_array().unwrap().len(), 1);
    f.check("compact");
}
#[test]
fn read_guards() {
    let f = Fixture::initial();
    fs::write(f.s.wt.join("product"), "pending").unwrap();
    f.check("pending");
    f.check("prepending");
    fs::write(f.s.wt.join("test.py"), "forbidden").unwrap();
    assert_eq!(f.check("forbidden")["reason"], "outside_scope:test.py");
    f.s.git(&["add", "product"]);
    f.check("staged");
    fs::write(f.s.main.join("product"), "main edit").unwrap();
    f.check("main");
}
#[test]
fn read_lock_serializes_git_check() {
    let f = Fixture::initial();
    let lock = fs::File::open(f.s.data.join("engine.lock")).unwrap();
    // SAFETY: the File owns the live descriptor until the lock is dropped.
    assert_eq!(unsafe { libc::flock(lock.as_raw_fd(), libc::LOCK_EX) }, 0);
    let mut child = spawn(&mut f.s.command(&["git-check"]));
    thread::sleep(Duration::from_millis(250));
    assert!(child.try_wait().unwrap().is_none());
    fs::write(f.s.wt.join("test.py"), "pending after lock").unwrap();
    drop(lock);
    let reply = finish(child, 10);
    assert_eq!(reply.status.code(), Some(1));
    assert!(reply.stdout.is_empty());
    assert_eq!(
        serde_json::from_slice::<Value>(&reply.stderr).unwrap(),
        f.check("lock")
    );
}
#[test]
fn read_sidecar_is_untrusted() {
    let f = Fixture::initial();
    let folder =
        f.s.data
            .join("checks")
            .join(f.tape["initial"]["flow_id"].as_str().unwrap())
            .join("0/1");
    fs::create_dir_all(&folder).unwrap();
    fs::write(
        folder.join("test.json"),
        r#"{"exit":true,"reason":"secret=foo"}"#,
    )
    .unwrap();
    fs::write(folder.join("rejected.json"), "").unwrap();
    symlink(&folder, folder.parent().unwrap().join("2")).unwrap();
    let report = f.check("sidecar");
    let attempt = &report["attempts"][0];
    assert_eq!(
        attempt["checks"],
        json!({"test":{"reason":"unknown","exit":null}})
    );
    assert_eq!(attempt["accepted"], false);
    assert_eq!(attempt["rejected"], true);
}
#[test]
fn read_reject_invalid_approval_or_green() {
    let f = Fixture::gate();
    let mut state = f.approved();
    state["approvals"]["gate_b"]["flow_id"] = json!("another");
    f.save("state.json", state.clone());
    assert_eq!(f.check("unapproved")["reason"], "approval_required");
    state["last_checks"]["test"]["exit"] = json!(1);
    f.save("state.json", state);
    assert_eq!(
        f.check("failed")["reason"],
        "required_local_check_not_passed:test"
    );
}
#[test]
fn read_publication() {
    let f = Fixture::gate();
    f.check("gate-evidence");
    f.check("gate-status");
    f.save("state.json", f.approved());
    f.check("approved");
    f.check("approved-git");
    fs::write(f.s.wt.join("product"), "changed").unwrap();
    assert_eq!(f.check("stale")["reason"], "stale_snapshot");
    f.check("changed");
}
#[test]
fn read_redaction_and_compact() {
    let f = Fixture::initial();
    let name = f.s.wt.join("token=private-value");
    fs::write(&name, "unexpected").unwrap();
    assert_eq!(f.check("redacted")["reason"], "outside_scope:[redacted]");
    fs::remove_file(name).unwrap();
    for i in 0..20 {
        fs::write(f.s.wt.join(format!("{i}{}", "x".repeat(30))), "").unwrap();
    }
    assert_eq!(f.check("truncated")["truncated"], true);
}
#[test]
fn read_doctor_without_python() {
    let f = Fixture::new();
    assert_eq!(f.check("doctor")["local_tools"], true);
}
#[test]
fn read_doctor() {
    let f = Fixture::new();
    let dir = f.s.root.join(".codex/skills/deliver");
    fs::create_dir_all(dir.join("bin")).unwrap();
    symlink(BIN, dir.join("bin/deliver-engine")).unwrap();
    let entry = dir.join("SKILL.md");
    let source = f.plugin.join("skills/deliver/SKILL.md");
    fs::copy(&source, &entry).unwrap();
    let clean = f.check("clean");
    assert_eq!(clean["checks"]["codex_install"], true);
    assert_eq!(clean["client_ready"], true);
    assert_eq!(clean["codex_hook"]["status"], "not_registered");
    fs::write(&entry, "edited").unwrap();
    f.check("edited");
    fs::remove_file(&entry).unwrap();
    symlink(source, entry).unwrap();
    f.check("linked");
    for (host, name) in [("github", "gh"), ("gitlab", "glab")] {
        let tool = f.s.root.join("tools").join(name);
        fs::write(&tool,"#!/bin/sh\necho secret\ntest \"$*\" = \"auth status\" && test \"$GH_PROMPT_DISABLED\" = 1\n").unwrap();
        fs::set_permissions(&tool, fs::Permissions::from_mode(0o755)).unwrap();
        f.s.git(&[
            "remote",
            "set-url",
            "origin",
            &format!("git@{host}.com:owner/project.git"),
        ]);
        assert_eq!(f.check(name)["checks"]["authenticated"], true);
        fs::write(&tool, "#!/bin/sh\necho token=secret >&2\nexit 1\n").unwrap();
        assert_eq!(
            f.check(&format!("{name}-fail"))["checks"]["authenticated"],
            false
        );
    }
}
