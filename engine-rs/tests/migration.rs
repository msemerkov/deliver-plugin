//! Import the recorded v1 document in an isolated worktree, preserving original bytes.
#![cfg(not(feature = "legacy-compat"))]
mod common;
#[path = "migration/shared.rs"]
mod shared;
#[path = "common/bounded.rs"]
mod test_bounded;
#[path = "common/hash.rs"]
mod test_hash;
use serde_json::{json, Value};
use shared::{overlay, Legacy, ARGS};
use std::{
    fs,
    os::unix::fs::{symlink, MetadataExt},
    path::Path,
    process::Output,
};

fn answer(out: Output, code: i32) -> Value {
    assert_eq!(out.status.code(), Some(code), "{out:?}");
    let (result, other) = if code == 0 {
        (out.stdout, out.stderr)
    } else {
        (out.stderr, out.stdout)
    };
    assert!(other.is_empty(), "{other:?}");
    serde_json::from_slice(&result).unwrap()
}

impl Legacy {
    fn write(&mut self, change: &Value) {
        let mut updated = overlay(
            serde_json::from_str(self.data["source"].as_str().unwrap()).unwrap(),
            change,
        );
        updated["worktree"] = match updated["worktree"].as_str().unwrap() {
            "$MAIN" => json!(self.s.main),
            "$WORK" => json!(self.s.wt),
            other => panic!("invalid fixture path {other}"),
        };
        let text = serde_json::to_string_pretty(&updated)
            .unwrap()
            .replace('\n', "\r\n")
            + "  \r\n";
        self.original = text.into_bytes();
        fs::write(&self.state, &self.original).unwrap();
    }
    fn invoke(&self, args: &[&str], code: i32) -> Value {
        let mut cmd = self.s.command(args);
        cmd.env_remove("DELIVER_SESSION_ID");
        answer(test_bounded::output(&mut cmd, 20), code)
    }
    fn migrate(&self, case: &Value, code: i32) -> Value {
        let mut args = ARGS.to_vec();
        args.extend(
            case["extra"]
                .as_array()
                .unwrap()
                .iter()
                .map(|v| v.as_str().unwrap()),
        );
        self.invoke(&args, code)
    }
    fn rejected(&self, name: &str, index: usize) {
        let case = &self.data["rejected"][name][index];
        assert_eq!(self.migrate(case, 1), case["error"]);
        assert_eq!(fs::read(&self.state).unwrap(), self.original);
    }
    fn compare(mut self, key: &str) {
        let case = self.data["accepted"][key].clone();
        if case["change"] != json!({}) {
            self.write(&case["change"]);
        }
        if key == "override" {
            self.rejected("override", 0);
        }
        let reply = self.migrate(&case, 0);
        let binary = Path::new(env!("CARGO_BIN_EXE_deliver-engine"))
            .canonicalize()
            .unwrap();
        let root = binary
            .ancestors()
            .find(|p| p.ends_with("engine-rs"))
            .and_then(Path::parent)
            .unwrap_or(Path::new(""));
        let repeated = self.check(key, &reply, root, false);
        let saved = fs::read(&self.state).unwrap();
        assert_eq!(self.invoke(ARGS, 0), repeated);
        assert_eq!(fs::read(&self.state).unwrap(), saved);
        self.intact();
    }
}

#[test]
fn migration_review() {
    Legacy::new().compare("review");
}
#[test]
fn migration_override() {
    Legacy::new().compare("override");
}
#[test]
fn migration_spec() {
    Legacy::new().compare("spec");
}
#[test]
fn migration_contract() {
    Legacy::new().compare("contract");
}
#[test]
fn migration_prototype() {
    Legacy::new().compare("prototype");
}
#[test]
fn migration_tests_first() {
    Legacy::new().compare("tests_first");
}
#[test]
fn migration_ci() {
    Legacy::new().compare("ci");
}

#[test]
fn migration_ambiguous_source_not_migrated() {
    let t = Legacy::new();
    let altered = [br#"{"version":2,"#.as_slice(), &t.original[1..]].concat();
    fs::write(&t.state, &altered).unwrap();
    assert_eq!(t.invoke(ARGS, 1)["reason"], "invalid_json");
    assert_eq!(fs::read(&t.state).unwrap(), altered);
    assert!(!t.backup.exists());
}
#[test]
fn migration_rejections() {
    let mut t = Legacy::new();
    let cases = t.data["rejected"]["rejections"].as_array().unwrap().clone();
    assert_eq!(cases.len(), 13);
    for (i, case) in cases.iter().enumerate() {
        t.write(&case["change"]);
        t.rejected("rejections", i);
        assert!(!t.backup.exists());
    }
    t.intact();
}
#[test]
fn migration_conflict() {
    let t = Legacy::new();
    fs::write(&t.backup, b"partial").unwrap();
    t.rejected("conflict", 0);
    assert_eq!(fs::read(&t.backup).unwrap(), b"partial");
    fs::remove_file(&t.backup).unwrap();
    symlink("state.json", &t.backup).unwrap();
    t.rejected("conflict", 1);
    assert!(t.backup.is_symlink());
}
#[test]
fn migration_same_backup() {
    let t = Legacy::new();
    fs::write(&t.backup, &t.original).unwrap();
    let inode = fs::metadata(&t.backup).unwrap().ino();
    t.invoke(ARGS, 0);
    assert_eq!(fs::metadata(&t.backup).unwrap().ino(), inode);
    assert_eq!(fs::read(&t.backup).unwrap(), t.original);
}

#[test]
fn migration_concurrent_migration() {
    let t = Legacy::new();
    let migrate = || test_bounded::output(t.s.command(ARGS).env_remove("DELIVER_SESSION_ID"), 15);
    let results = std::thread::scope(|scope| {
        let first = scope.spawn(migrate);
        let second = migrate();
        [first.join().unwrap(), second]
    });
    let [one, two] = results.map(|out| answer(out, 0));
    assert_eq!(one, two);
    assert_eq!(fs::read(&t.backup).unwrap(), t.original);
    assert_eq!(
        fs::read_dir(t.metrics)
            .unwrap()
            .filter(|e| e
                .as_ref()
                .unwrap()
                .path()
                .extension()
                .is_some_and(|s| s == "json"))
            .count(),
        1
    );
}

#[test]
fn migration_native_v2() {
    let mut t = Legacy::new();
    fs::remove_file(&t.state).unwrap();
    fs::remove_file(t.s.wt.join(".deliver.yaml")).unwrap();
    fs::write(t.s.wt.join("product"), "initial").unwrap();
    t.invoke(
        &[
            "init",
            "--config",
            ".agents/deliver/config.json",
            "--base",
            "main",
            "--route",
            "light",
        ],
        0,
    );
    t.original = fs::read(&t.state).unwrap();
    t.rejected("native_v2", 0);
    assert!(!t.backup.exists());
    // Also reject the exact shape produced by 2.8 init on this checkout.
    let mut previous: Value =
        serde_json::from_str(include_str!("fixtures/migration/native-v2.json")).unwrap();
    previous["main"] = json!(t.s.main);
    previous["worktree"] = json!(t.s.wt);
    previous["checksum"] = json!(shared::hash::digest(&previous));
    t.original = previous.to_string().into_bytes();
    fs::write(&t.state, &t.original).unwrap();
    t.rejected("native_v2", 0);
    assert!(!t.backup.exists());
}
#[test]
fn migration_shadow() {
    let t = Legacy::new();
    let args = [&["--shadow"][..], ARGS].concat();
    assert_eq!(t.invoke(&args, 1), t.data["rejected"]["shadow"]);
    assert_eq!(fs::read(&t.state).unwrap(), t.original);
    assert!(!t.s.data.join("shadow.json").exists());
}
