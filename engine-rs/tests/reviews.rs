//! Native replay of the 2.8 review contracts. These tests run only the built
//! executable, with a private HOME and an empty tool directory.
#![cfg(not(feature = "legacy-compat"))]

use serde_json::{json, Value};
use std::{
    fs,
    io::Write,
    os::unix::fs::symlink,
    path::{Path, PathBuf},
    process::{Command, Output, Stdio},
    sync::atomic::{AtomicUsize, Ordering},
};

#[path = "reviews/lint.rs"]
mod lint;
#[path = "reviews/merge.rs"]
mod merge;
#[path = "reviews/reports.rs"]
mod reports;
#[path = "reviews/stop.rs"]
mod stop;

struct Sandbox(PathBuf);
impl Sandbox {
    fn new() -> Self {
        static ID: AtomicUsize = AtomicUsize::new(0);
        let id = ID.fetch_add(1, Ordering::Relaxed);
        let root = std::env::temp_dir()
            .canonicalize()
            .unwrap()
            .join(format!("deliver-review-{}-{id}", std::process::id()));
        fs::create_dir(&root).unwrap();
        fs::create_dir(root.join("tools")).unwrap();
        Self(root)
    }
    fn command(&self, name: &str) -> Command {
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_deliver-engine"));
        cmd.current_dir(&self.0)
            .env_clear()
            .env("PATH", self.0.join("tools"))
            .env("HOME", &self.0)
            .arg(name);
        cmd
    }
    fn run(&self, name: &str, args: &[&str], code: i32) -> Output {
        let out = self.command(name).args(args).output().unwrap();
        assert_eq!(out.status.code(), Some(code), "{args:?}: {out:?}");
        out
    }
}
impl Drop for Sandbox {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}

fn report(raw: &[u8]) -> Value {
    let mut doc: Value = serde_json::from_slice(raw).unwrap();
    let time = doc.as_object_mut().unwrap().remove("created_at").unwrap();
    let stamp = time.as_str().unwrap();
    assert_eq!(stamp.len(), 20);
    assert!(stamp.ends_with('Z'));
    chrono::DateTime::parse_from_rfc3339(stamp).unwrap();
    doc
}

const REL: &str = "My Project/.agents/deliver/reports/check one.json";
const CORRECT: &str = "deliver-correctness-reviewer";

fn issue() -> Value {
    json!({"id":"A","summary":"Проверка","rule":"","location":"","fix":"",
        "owner":"tester","severity":"MAJOR","source":"reviewer"})
}

fn clean() -> Value {
    json!({"verdict":"NO_OBJECTIONS", "issues":[]})
}
