//! Native CLI regressions against immutable Deliver 2.8 expectations.
mod common;
#[path = "common/inventory.rs"]
mod snapshot;
use common::Sandbox;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use snapshot::inventory;
use std::{
    fs,
    os::unix::fs::{symlink, PermissionsExt},
    path::{Path, PathBuf},
    process::Command,
};

fn invoke(cmd: &mut Command, reason: Option<&str>) -> Value {
    let output = cmd.output().unwrap();
    assert_eq!(
        output.status.code(),
        Some(i32::from(reason.is_some())),
        "{cmd:?}: {output:?}"
    );
    if let Some(reason) = reason {
        assert!(output.stdout.is_empty());
        let mut reply: Value = serde_json::from_slice(&output.stderr).unwrap();
        if reason == "stale_snapshot" {
            let note = reply.as_object_mut().unwrap().remove("diagnostic").unwrap();
            assert_eq!(note["reason"], reason);
            assert_eq!(note["next_action"], "evidence");
            assert_eq!(note["evidence"], "deliver-engine evidence");
            assert!(!note["hint"].as_str().unwrap().is_empty());
        }
        assert_eq!(reply, json!({"accepted":false,"reason":reason}));
        reply
    } else {
        assert!(output.stderr.is_empty(), "{output:?}");
        serde_json::from_slice(&output.stdout).unwrap()
    }
}

// Independently reproduce the fixture's JSON wire format, including ASCII escapes.
fn checksum(doc: &Value) -> String {
    use std::fmt::Write;
    let mut raw = String::new();
    let mut encoded = doc.to_string();
    if let Some(notes) = doc.get("notes") {
        // The fixed validation vector has the oracle's exact exponent spelling.
        let expected = r#"["русский текст","🧪","\u007f",1e-05,1e-08,-0.0,1e+16]"#;
        assert_eq!(*notes, serde_json::from_str::<Value>(expected).unwrap());
        encoded = encoded.replace(&notes.to_string(), expected);
    }
    for unit in encoded.encode_utf16() {
        if unit < 127 {
            raw.push(unit as u8 as char);
        } else {
            write!(raw, "\\u{unit:04x}").unwrap();
        }
    }
    format!("{:x}", Sha256::digest(raw.as_bytes()))
}

impl Sandbox {
    fn read_cmd(&self, cmd: &mut Command, reason: Option<&str>) -> Value {
        let before = inventory(&self.root);
        let reply = invoke(cmd, reason);
        assert_eq!(inventory(&self.root), before, "{cmd:?}");
        reply
    }
    fn read(&self, args: &[&str]) -> Value {
        self.read_cmd(&mut self.command(args), None)
    }
    fn reject(&self, args: &[&str], reason: &str) {
        self.read_cmd(&mut self.command(args), Some(reason));
    }
    fn state(&self) -> PathBuf {
        self.data.join("state.json")
    }
    fn write_state(&self, mut doc: Value) {
        doc.as_object_mut().unwrap().remove("checksum");
        doc["checksum"] = json!(checksum(&doc));
        fs::write(self.state(), doc.to_string()).unwrap();
    }
    fn start(&self, case: &str) -> Value {
        let path = self.data.join("config.json");
        let mut cfg = json!({"product":["product"],"tests":["test.py"],"test":["true"]});
        if case == "interactive" {
            cfg["main_checkout"] = json!("interactive");
        }
        fs::write(&path, cfg.to_string()).unwrap();
        let mut args = vec![
            "init",
            "--config",
            path.to_str().unwrap(),
            "--host",
            "test",
            "--base",
            "main",
            "--route",
            "light",
            "--order",
            "code-first",
        ];
        if case == "shadow" {
            args.insert(0, "--shadow");
        }
        let initial = invoke(&mut self.command(&args), None);
        assert_eq!(initial["step"], "implement");
        assert_eq!(initial["revision"], 0);
        assert_eq!(initial["diff_base"], self.git(&["rev-parse", "main"]));
        initial
    }
    fn intact(&self) {
        assert_eq!(
            fs::read(self.main.join("product")).unwrap(),
            b"unsaved user edits"
        );
        assert_eq!(
            fs::read(self.main.join(".gitignore")).unwrap(),
            b".agents/\n"
        );
        assert_eq!(fs::read_dir(&self.main).unwrap().count(), 3);
    }
    fn snapshot(&self, files: &Value) {
        let expected = json!({"snapshot":checksum(files),"count":files.as_object().unwrap().len()});
        for args in [&["snapshot"][..], &["snapshot", "--inspect"]] {
            assert_eq!(self.read(args), expected);
        }
    }
    fn verify(&self, shadow: bool) -> Value {
        let prefix = if shadow { vec!["--shadow"] } else { vec![] };
        let state = self.read(&[prefix.as_slice(), &["status"]].concat());
        let mut expected = json!({});
        for key in ["version", "mode", "flow_id", "revision", "step"] {
            expected[key] = state[key].clone();
        }
        assert_eq!(
            self.read(&[prefix.as_slice(), &["validate-state"]].concat()),
            expected
        );
        state
    }
    fn view(&self, case: &str, initial: &Value) {
        let mut views: Value = serde_json::from_str(
            &include_str!("fixtures/cli/views.json")
                .replace("$FLOW", initial["flow_id"].as_str().unwrap()),
        )
        .unwrap();
        let expected = &mut views[case];
        let root = Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .to_str()
            .unwrap();
        let mut args = vec!["next", "--plugin-root", root];
        if case == "shadow" {
            args.insert(0, "--shadow");
        }
        let before = chrono::DateTime::<chrono::Utc>::from(std::time::SystemTime::now());
        let mut actual = self.read(&args);
        expected["diff_base"] = initial["diff_base"].clone();
        if case != "approved" {
            expected["plugin_version"] = json!(env!("CARGO_PKG_VERSION"));
        }
        let path = expected["instructions"]["path"]
            .as_str()
            .unwrap()
            .replace("$PLUGIN", root);
        expected["instructions"]["path"] = json!(path);
        if case == "budget" {
            assert_eq!(actual["task_budget"]["paused"], true);
            let seconds = &mut actual["task_budget"]["used"]["seconds"];
            let state: Value = serde_json::from_slice(&fs::read(self.state()).unwrap()).unwrap();
            let start =
                chrono::DateTime::parse_from_rfc3339(state["journal"][0]["at"].as_str().unwrap())
                    .unwrap();
            let start = start.with_timezone(&chrono::Utc);
            let elapsed = seconds.as_i64().unwrap();
            assert!(((before - start).num_seconds().saturating_sub(1).max(0)
                ..=(chrono::DateTime::<chrono::Utc>::from(std::time::SystemTime::now()) - start)
                    .num_seconds()
                    + 1)
                .contains(&elapsed));
            *seconds = json!(0);
        }
        assert_eq!(actual, *expected);
    }
}

#[test]
fn instructions() {
    // Canonical SHA-256 of deliver_engine.instructions.STEPS from tag deliver--v2.8.0.
    let table: Value = serde_json::from_str(include_str!("../src/steps.json")).unwrap();
    assert_eq!(
        checksum(&table),
        "85f406f9b0b715b0b018d78911633dbb804859af08ec6ae5d1163c1fba1fd741"
    );
}

#[test]
fn steps() {
    let s = Sandbox::new();
    let golden: Value = serde_json::from_str(include_str!("fixtures/cli/steps.json")).unwrap();
    for route in ["light", "spec", "prototype-first", "contract-first"] {
        let choices = &golden[route];
        assert_eq!(s.read(&["steps", route]), choices["code-first"]);
        for order in ["code-first", "tests-first"] {
            assert_eq!(s.read(&["steps", route, order]), choices[order]);
        }
    }
    assert_eq!(
        s.read(&["--shadow", "steps", "light", "--compact"]),
        golden["light"]["code-first"]
    );
    assert_eq!(
        s.read(&["--compact", "steps", "spec"]),
        golden["spec"]["code-first"]
    );
    assert_eq!(
        s.read(&["--shadow", "--compact", "steps", "contract-first"]),
        golden["contract-first"]["code-first"]
    );
    s.reject(&["steps", "bad"], "invalid_route");
    s.reject(&["steps", "light", "wrong"], "invalid_order");
}

#[test]
fn mode() {
    let s = Sandbox::new();
    let pref = s.root.join(".config/deliver/engine-mode.json");
    let enforce = json!({"mode":"enforce"});
    assert_eq!(s.read(&["mode"]), enforce);
    s.reject(&["set-default", "legacy"], "unsupported_command");
    assert!(!pref.exists());
    fs::create_dir_all(pref.parent().unwrap()).unwrap();
    for text in [r#"{"mode":"legacy"}"#, "not json"] {
        fs::write(&pref, text).unwrap();
        assert_eq!(
            s.read_cmd(
                s.command(&["--compact", "mode"])
                    .env("DELIVER_ENGINE", "legacy"),
                None
            ),
            enforce
        );
        s.reject(&["set-default", "enforce"], "unsupported_command");
        assert_eq!(fs::read_to_string(&pref).unwrap(), text);
    }
    s.start("default");
    let mode = |reason| s.read_cmd(s.command(&["mode"]).env("DELIVER_ENGINE", "legacy"), reason);
    assert_eq!(mode(None), enforce);
    for (version, reason) in [
        (2, "state_checksum_mismatch"),
        (1, "unsupported_state_use_migrate_for_v1"),
    ] {
        fs::write(s.state(), json!({"version":version}).to_string()).unwrap();
        mode(Some(reason));
    }
}

#[test]
fn smoke() {
    let s = Sandbox::new();
    let mut v: Value =
        serde_json::from_str(include_str!("../../tests/engine/fixture-v2-270.json")).unwrap();
    let head = s.git(&["rev-parse", "HEAD"]);
    v["worktree"] = json!(s.wt);
    v["main"] = json!(s.main);
    v["before"]["head"] = json!(head);
    v["main_before"]["head"] = json!(head);
    v["diff_base"] = json!(head);
    s.write_state(v.clone());
    let saved = fs::read(s.state()).unwrap();
    assert_eq!(s.read(&["validate-state"])["step"], "implement");
    assert_eq!(
        s.read(&["next"])["expected"],
        json!(["implement", "invalidate", "abort"])
    );
    s.snapshot(&v["before"]["files"]);
    let raw = |args: &[&str]| {
        let out = s.command(args).output().unwrap();
        assert!(out.status.success());
        out.stdout
    };
    assert_eq!(raw(&["snapshot"]), raw(&["snapshot", "--inspect"]));
    assert_eq!(s.read(&["snapshot"])["snapshot"], v["snapshot"]);
    s.reject(&["ship"], "unsupported_command");
    assert_eq!(fs::read(s.state()).unwrap(), saved);
    s.intact();
}

#[test]
fn only_read_commands() {
    let s = Sandbox::new();
    s.start("default");
    for name in ["init", "approve", "event", "ship", "publish", "run"] {
        s.reject(&[name], "unsupported_command");
    }
    s.reject(&["sync-chat"], "no_bound_chat_decision");
    for name in ["resume", "sync-chat"] {
        s.reject(&[name, "--invalid"], "unsupported_command");
    }
    s.reject(&["next", "publish"], "unsupported_command");
}

#[test]
fn shadow() {
    let s = Sandbox::new();
    let initial = s.start("shadow");
    s.verify(true);
    s.view("shadow", &initial);
    assert!(!s.state().exists());
}

#[test]
fn interactive() {
    let s = Sandbox::new();
    let initial = s.start("interactive");
    s.view("interactive", &initial);
    fs::write(s.main.join("product"), "late").unwrap();
    s.view("late", &initial);
    s.reject(&["snapshot", "--inspect"], "main_confirmation_required");
}

#[test]
fn budget_not_ignored() {
    let s = Sandbox::new();
    let initial = s.start("default");
    let mut state: Value = serde_json::from_slice(&fs::read(s.state()).unwrap()).unwrap();
    state["config"]["task_budget"] = json!({"tokens":1});
    s.write_state(state);
    s.view("budget", &initial);
}

#[test]
fn validation() {
    let s = Sandbox::new();
    s.start("default");
    let mut doc: Value = serde_json::from_slice(&fs::read(s.state()).unwrap()).unwrap();
    // The oracle uses two-digit exponents and an explicit plus for 1e16.
    let notes = r#"["русский текст","🧪","\u007f",1e-05,1e-08,-0.0,1e+16]"#;
    doc["notes"] = serde_json::from_str(notes).unwrap();
    s.write_state(doc.clone());
    s.verify(false);
    let initial = &doc["journal"][0];
    let journal = |step: &str| {
        let mut row = initial.clone();
        row["next_step"] = json!(step);
        json!({"step":step,"journal":[row]})
    };
    for (patch, reason) in [
        (json!({"snapshot":""}), "invalid_binding"),
        (json!({"mr_id":"a"}), "invalid_publication"),
        (
            json!({"repository_profile":{"commands_digest":"bad"}}),
            "unconfirmed_local_checks",
        ),
        (json!({"route":"unknown"}), "invalid_route"),
        (json!({"spec_order":"bad"}), "invalid_order"),
        (json!({"class":"major"}), "incompatible_route"),
        (json!({"branch":"other"}), "wrong_worktree_or_branch"),
        (json!({"mode":"shadow"}), "wrong_mode"),
        (
            json!({"revision":1,"journal":[initial,initial]}),
            "invalid_journal",
        ),
        (journal("ci"), "missing_publication"),
        (journal("publish"), "gate_b_required"),
    ] {
        let mut bad = doc.clone();
        bad.as_object_mut()
            .unwrap()
            .extend(patch.as_object().unwrap().clone());
        s.write_state(bad);
        for name in ["next", "validate-state"] {
            s.reject(&[name], reason);
        }
    }
    fs::rename(s.state(), s.data.join("saved")).unwrap();
    symlink("saved", s.state()).unwrap();
    s.reject(&["next"], "unsafe_state_file");
}

fn file(mode: u32, bytes: &[u8]) -> String {
    format!("{mode}:{:x}", Sha256::digest(bytes))
}
fn initial_files() -> Value {
    json!({".gitignore":file(0o644,b".agents/\n"),"product":file(0o644,b"initial")})
}

#[test]
fn plain_snapshot_checks_root_and_head_and_reads_unstaged_content() {
    let s = Sandbox::new();
    s.git(&["checkout", "--detach"]);
    fs::write(s.wt.join("product"), "staged").unwrap();
    s.git(&["add", "product"]);
    fs::write(s.wt.join("product"), "working").unwrap();
    let mut files = initial_files();
    files["product"] = json!(file(0o644, b"working"));
    assert_eq!(
        s.read(&["snapshot"]),
        json!({"snapshot":checksum(&files),"count":2})
    );
    s.read_cmd(
        s.command(&["snapshot"]).current_dir(&s.data),
        Some("run_from_worktree_root"),
    );
    s.git(&["symbolic-ref", "HEAD", "refs/heads/unborn"]);
    s.reject(&["snapshot"], "git_rev-parse_failed");
}

#[test]
fn snapshot_and_cache() {
    let s = Sandbox::new();
    s.start("default");
    let cache = s.data.join("fingerprints.bin");
    assert!(cache.is_file());
    let mut files = initial_files();
    s.snapshot(&files);
    let product = s.wt.join("product");
    fs::write(&product, "changed").unwrap();
    files["product"] = json!(file(0o644, b"changed"));
    s.snapshot(&files);
    fs::set_permissions(&product, fs::Permissions::from_mode(0o755)).unwrap();
    s.git(&["add", "product"]);
    files["product"] = json!(file(0o755, b"changed"));
    let name = "имя\t\"😀\n";
    let bytes: Vec<u8> = (0..=255).collect();
    fs::write(s.wt.join(name), &bytes).unwrap();
    fs::set_permissions(s.wt.join(name), fs::Permissions::from_mode(0o644)).unwrap();
    files[name] = json!(file(0o644, &bytes));
    symlink("missing", s.wt.join("link")).unwrap();
    files["link"] = json!("link:missing");
    s.snapshot(&files);
    fs::write(cache, "damaged").unwrap();
    s.snapshot(&files);
    fs::remove_file(product).unwrap();
    files.as_object_mut().unwrap().remove("product");
    s.snapshot(&files);
    fs::write(s.main.join("product"), "later edit").unwrap();
    s.reject(&["snapshot", "--inspect"], "main_checkout_changed:product");
}

#[test]
fn preflight_without_state_is_read_only() {
    let s = Sandbox::new();
    for cmd in ["preflight", "validate-state"] {
        s.reject(
            &[cmd],
            "[Errno 2] No such file or directory: '.agents/deliver/state.json'",
        );
    }
}

#[test]
fn advice_cannot_change_active_route() {
    let s = Sandbox::new();
    s.start("default");
    let before = s.verify(false);
    s.snapshot(&initial_files());
    let advice = s.read(&[
        "--compact",
        "recommend-route",
        "--route",
        "light",
        "--class",
        "patch",
        "--risk",
        "payments",
        "--paths",
        "product",
        "--lines",
        "2",
        "--coverage",
        "adequate",
        "--requirements",
        "clear",
    ]);
    assert_eq!(advice["recommended"], "minor/spec");
    assert_eq!(s.verify(false), before);
    s.snapshot(&initial_files());
}

#[test]
fn snapshot_and_next() {
    let s = Sandbox::new();
    let initial = s.start("default");
    let mut files = initial_files();
    assert_eq!(initial["snapshot"], checksum(&files));
    let state = s.verify(false);
    assert_eq!(state["version"], 2);
    assert_eq!(state["mode"], "enforce");
    assert_eq!(state["before"]["files"], files);
    s.snapshot(&files);
    s.view("default", &initial);
    assert_eq!(s.read(&["next"]), initial);
    fs::write(s.wt.join("product"), "changed").unwrap();
    files["product"] = json!(file(0o644, b"changed"));
    s.snapshot(&files);
    let check = s.read(&["git-check"]);
    assert_eq!(check["git"]["main_unchanged"], true);
    assert_eq!(check["git"]["changed_since_event"], json!(["product"]));
    assert_eq!(s.read(&["next"]), initial);
    s.intact();
}

#[test]
fn invalid_state() {
    let s = Sandbox::new();
    s.start("default");
    let doc: Value = serde_json::from_slice(&fs::read(s.state()).unwrap()).unwrap();
    for (field, val, reason) in [
        ("step", json!("publish"), "state_checksum_mismatch"),
        ("revision", json!(1), "invalid_journal"),
        ("version", json!(99), "unsupported_state_use_migrate_for_v1"),
    ] {
        let mut bad = doc.clone();
        bad[field] = val;
        if field == "revision" {
            s.write_state(bad);
        } else {
            fs::write(s.state(), bad.to_string()).unwrap();
        }
        for name in ["status", "next", "validate-state"] {
            s.reject(&[name], reason);
        }
    }
}

#[test]
fn replay() {
    let s = Sandbox::new();
    let initial = s.start("default");
    fs::write(s.wt.join("product"), "fixed").unwrap();
    let event = |kind: &str, id: &str| {
        s.command(&[
            "event",
            kind,
            "--flow",
            initial["flow_id"].as_str().unwrap(),
            "--rev",
            "0",
            "--id",
            id,
        ])
    };
    let first = invoke(&mut event("implement", "implement-1"), None);
    assert!(first.get("duplicate").is_none());
    assert_eq!(first["flow_id"], initial["flow_id"]);
    assert_eq!(first["revision"], 1);
    assert_eq!(first["step"], "tests");
    assert_eq!(first["expected"], json!(["tests", "invalidate", "abort"]));
    assert_ne!(first["snapshot"], initial["snapshot"]);
    let mut files = initial_files();
    files["product"] = json!(file(0o644, b"fixed"));
    s.snapshot(&files);
    let saved = s.verify(false);
    let mut expected = first.clone();
    expected["duplicate"] = json!(true);
    assert_eq!(
        invoke(&mut event("implement", "implement-1"), None),
        expected
    );
    invoke(
        &mut event("abort", "implement-1"),
        Some("conflicting_event_id"),
    );
    invoke(
        &mut event("implement", "implement-2"),
        Some("stale_revision"),
    );
    assert_eq!(s.verify(false), saved);
    assert_eq!(s.read(&["next"]), first);
    s.view("replay", &initial);
    s.intact();
}

#[test]
fn stale_approval() {
    let s = Sandbox::new();
    // Recorded after the 2.8 fixture's isolated chat hook accepted Gate B.
    let fixture: Value = serde_json::from_str(include_str!("fixtures/cli/approved.json")).unwrap();
    fs::write(s.wt.join("product"), "updated").unwrap();
    for (name, bytes) in fixture["files"].as_object().unwrap() {
        let path = s.data.join(name);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, bytes.as_str().unwrap()).unwrap();
    }
    let head = s.git(&["rev-parse", "HEAD"]);
    let mut doc: Value =
        serde_json::from_str(&fixture["state"].to_string().replace("$HEAD", &head)).unwrap();
    doc["main"] = json!(s.main);
    doc["worktree"] = json!(s.wt);
    s.write_state(doc.clone());
    let ready = s.read(&["preflight"]);
    assert_eq!(ready["step"], "publish");
    assert_eq!(ready["revision"], 5);
    assert_eq!(ready["snapshot"], doc["snapshot"]);
    s.verify(false);
    let mut files = initial_files();
    files["product"] = json!(file(0o644, b"updated"));
    s.snapshot(&files);
    s.view("approved", &doc);
    fs::write(s.wt.join("product"), "after approval").unwrap();
    files["product"] = json!(file(0o644, b"after approval"));
    s.snapshot(&files);
    s.reject(&["preflight"], "stale_snapshot");
    s.verify(false);
    s.view("approved", &doc);
    s.intact();
}

#[test]
fn identity_probes_preserve_error_order_and_wait_for_both_results() {
    let s = Sandbox::new();
    let tools = s.root.join("probes");
    fs::create_dir(&tools).unwrap();
    let git = tools.join("git");
    fs::write(
        &git,
        r#"#!/bin/sh
for arg in "$@"; do
    case "$arg" in
        rev-parse)
            if test "$FIRST" = fail; then exit 1; fi
            printf '%s\nfeature/demo\n' "$FIRST"
            exit 0 ;;
        worktree)
            printf 'finished' > "$TRACE"
            exit 1 ;;
    esac
done
exit 2
"#,
    )
    .unwrap();
    fs::set_permissions(&git, fs::Permissions::from_mode(0o700)).unwrap();
    for (first, reason) in [
        ("fail", "git_rev-parse_failed"),
        ("/wrong", "run_from_worktree_root"),
        (s.wt.to_str().unwrap(), "git_worktree_failed"),
    ] {
        let trace = s.root.join(reason);
        let mut command = s.command(&["validate-state"]);
        command
            .env("PATH", &tools)
            .env("FIRST", first)
            .env("TRACE", &trace);
        invoke(&mut command, Some(reason));
        assert_eq!(fs::read_to_string(trace).unwrap(), "finished");
    }
}
