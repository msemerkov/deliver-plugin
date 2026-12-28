//! Interrupt the same test-only writer used by the differential suite.
use crate::test_sandbox as common;
mod shared;
use crate::test_crash as crash;
use serde_json::{json, Value};
use shared::{persist, state, Run};
use std::{env, fs, process::Command};

fn setup() -> Run {
    Run::new("scope_and_invalidations", &crate::plugin_root().unwrap())
}
#[test]
fn literal_paths_are_not_reexpanded() {
    use std::path::Path;
    let main = Path::new(r#"/tmp/"$WORK"/$PLUGIN/main"#);
    let work = Path::new(r#"/tmp/$MAIN/$PLUGIN/work"#);
    let plugin = Path::new(r#"/tmp/$WORK/$MAIN/plugin"#);
    let mut fields = json!({"checkouts":["$MAIN","$WORK"],"guide":"$PLUGIN/guide.md"});
    shared::expand(&mut fields, main, work, plugin);
    assert_eq!(
        fields,
        json!({"checkouts":[main,work],"guide":plugin.join("guide.md")})
    );
}
fn child(t: &Run, name: &str) -> Command {
    let mut cmd = t.s.base(env::current_exe().unwrap().to_str().unwrap());
    cmd.args(["--ignored", "--nocapture", "--exact", name])
        .env_remove("DELIVER_SESSION_ID")
        .env("DELIVER_TEST_REQUEST", t.calls[1]["args"].to_string());
    cmd
}

#[test]
fn crash_replay() {
    let t = setup();
    let kill = |mark: &str| {
        crash::kill(
            child(&t, "storage::crash_writer")
                .env("DELIVER_TEST_CRASH", format!(".agents/deliver/{mark}")),
        );
    };
    let old = fs::read(&t.path).unwrap();
    for cut in ["state.json:partial", "state.json:synced"] {
        kill(cut);
        assert_eq!(old, fs::read(&t.path).unwrap());
    }
    kill("state.json:renamed");
    let committed = fs::read(&t.path).unwrap();
    assert_eq!(state(&t.path)["revision"], 1);
    kill("progress.json:committed");
    for _ in 0..2 {
        let out = child(&t, "spec_contract::replay").output().unwrap();
        assert!(out.status.success(), "{out:?}");
        let stdout = String::from_utf8(out.stdout).unwrap();
        let reply: Value = serde_json::from_str(
            stdout
                .lines()
                .find_map(|l| l.strip_prefix("SPEC "))
                .unwrap(),
        )
        .unwrap();
        assert_eq!(reply["Ok"]["duplicate"], true, "{reply}");
        assert_eq!(committed, fs::read(&t.path).unwrap());
        t.projections(&t.calls[1]);
    }
}

#[test]
fn external_journal_edit_before_commit() {
    let t = setup();
    let mut doc = state(&t.path);
    doc["journal"][0]["reason"] = json!("external edit");
    let mut edit = Vec::new();
    crash::edit_before_commit(
        child(&t, "storage::crash_writer")
            .env("DELIVER_TEST_PAUSE", ".agents/deliver/state.json:synced")
            .env("DELIVER_TEST_REJECTION", "stale_revision"),
        || {
            persist(&t.path, &doc);
            edit = fs::read(&t.path).unwrap();
        },
    );
    assert_eq!(edit, fs::read(&t.path).unwrap());
    assert_eq!(state(&t.path), doc);
}
