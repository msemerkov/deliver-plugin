//! Interrupt the writer at backup, state and projection boundaries.
use crate::test_crash as crash;
use crate::test_sandbox as common;
mod shared;
use serde_json::{json, Value};
use shared::{Legacy, ARGS};
use std::{env, fs, process::Command};

impl Legacy {
    fn child(&self, name: &str) -> Command {
        let mut cmd = self.s.base(env::current_exe().unwrap().to_str().unwrap());
        cmd.args(["--ignored", "--nocapture", "--exact", name])
            .env_remove("DELIVER_SESSION_ID")
            .env("DELIVER_TEST_REQUEST", json!(ARGS).to_string());
        cmd
    }

    fn migrate(&self) -> Value {
        let out = crate::test_bounded::output(&mut self.child("spec_contract::replay"), 20);
        assert!(out.status.success(), "{out:?}");
        let stdout = String::from_utf8(out.stdout).unwrap();
        let data = stdout
            .lines()
            .find_map(|line| line.strip_prefix("SPEC "))
            .unwrap();
        let result: Value = serde_json::from_str(data).unwrap();
        assert!(result["Ok"].is_object(), "{result}");
        result["Ok"].clone()
    }

    fn restart(&self) {
        let reply = self.migrate();
        let expected = self.check("review", &reply, &crate::plugin_root().unwrap(), true);
        let before = fs::read(&self.state).unwrap();
        assert_eq!(self.migrate(), expected);
        assert_eq!(fs::read(&self.state).unwrap(), before);
        self.intact();
    }

    fn cut(&self, point: &str) {
        crash::kill(
            self.child("storage::crash_writer")
                .env("DELIVER_TEST_CRASH", format!(".agents/deliver/{point}")),
        );
    }

    fn external_edit(&self, backup: bool, reason: &str) {
        let (path, other) = if backup {
            (&self.backup, &self.state)
        } else {
            (&self.state, &self.backup)
        };
        crash::edit_before_commit(
            self.child("storage::crash_writer")
                .env("DELIVER_TEST_PAUSE", ".agents/deliver/state.json:synced")
                .env("DELIVER_TEST_REJECTION", reason),
            || fs::write(path, b"external edit").unwrap(),
        );
        assert_eq!(fs::read(path).unwrap(), b"external edit");
        assert_eq!(fs::read(other).unwrap(), self.original);
        assert!(!self.metrics.exists());
        self.intact();
    }
}

#[test]
fn external_state_edit() {
    Legacy::new().external_edit(false, "legacy_state_changed");
}
#[test]
fn external_backup_edit() {
    Legacy::new().external_edit(true, "legacy_backup_conflict");
}

#[test]
fn partial_backup() {
    let t = Legacy::new();
    for cut in ["state.v1.json:partial", "state.v1.json:synced"] {
        t.cut(cut);
        assert_eq!(fs::read(&t.state).unwrap(), t.original);
        assert!(!t.backup.exists());
    }
    t.restart();
}

#[test]
fn backup_published() {
    let t = Legacy::new();
    t.cut("state.v1.json:linked");
    assert_eq!(fs::read(&t.state).unwrap(), t.original);
    assert_eq!(fs::read(&t.backup).unwrap(), t.original);
    t.restart();
}
#[test]
fn partial_state() {
    let t = Legacy::new();
    for cut in ["state.json:partial", "state.json:synced"] {
        t.cut(cut);
        assert_eq!(fs::read(&t.state).unwrap(), t.original);
        assert_eq!(fs::read(&t.backup).unwrap(), t.original);
    }
    t.restart();
}

fn committed_state(point: &str) {
    let t = Legacy::new();
    t.cut(point);
    let before = fs::read(&t.state).unwrap();
    t.restart();
    assert_eq!(fs::read(&t.state).unwrap(), before);
}
#[test]
fn committed() {
    committed_state("state.json:renamed");
}
#[test]
fn between_projections() {
    committed_state("progress.json:committed");
}
