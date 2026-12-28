//! Run with the isolated account lookup in cfg(test), preserving host receipts.
#[path = "fixture.rs"]
mod fixture;
use crate::test_bounded;
use fixture::{save, Fixture};
use serde_json::{json, Value};
use std::{fs, os::unix::process::ExitStatusExt};

impl Fixture {
    fn invoke(&self, args: &[&str], kill: Option<&str>) -> Value {
        let mut cmd = self
            .s
            .base(std::env::current_exe().unwrap().to_str().unwrap());
        self.configure(&mut cmd);
        let path = self.tools.join("args");
        fs::write(&path, json!(args).to_string()).unwrap();
        cmd.args(["--ignored", "--exact", "publication_replay", "--nocapture"])
            .stdin(fs::File::open(path).unwrap());
        if let Some(stage) = kill {
            cmd.env("DELIVER_TEST_PUBLICATION_FAULT", stage);
        }
        if args == ["resume"] && self.data["patch"]["session_id"] == "new-owner" {
            cmd.env("DELIVER_SESSION_ID", "new-owner");
        }
        let result = test_bounded::output(&mut cmd, 45);
        if kill.is_some() {
            assert_eq!(result.status.signal(), Some(libc::SIGKILL), "{result:?}");
            return Value::Null;
        }
        assert!(result.status.success(), "{result:?}");
        let stdout = String::from_utf8(result.stdout).unwrap();
        serde_json::from_str(
            stdout
                .split_once("PUBLICATION ")
                .unwrap()
                .1
                .lines()
                .next()
                .unwrap(),
        )
        .unwrap()
    }
    fn run(&self, args: &[&str]) -> Value {
        self.invoke(args, None)
    }
    fn interrupt(&self, stage: &str) {
        self.invoke(&self.ship(), Some(stage));
    }
}

fn compare(flow: &str) {
    let f = Fixture::new(flow);
    let out = f.run(&f.ship());
    assert_eq!(out["step"], "ci", "{out}");
    f.compare(&out, false);
    f.once();
    assert_eq!(f.run(&f.ship())["reason"], "stale_ship_request");
    f.once();
}

#[test]
fn ship_github() {
    compare("ship-github")
}
#[test]
fn ship_gitlab() {
    compare("ship-gitlab")
}

fn recovery(name: &str, stage: &str) {
    let f = Fixture::new(name);
    f.interrupt(stage);
    let state = f.state();
    assert_eq!(
        state["publication"]["intent"],
        stage.trim_start_matches("before-")
    );
    assert_eq!(state["journal"], f.data["ready"]["journal"]);
    if stage.starts_with("before-") {
        let before = fs::read(&f.path).unwrap();
        let writes = fs::read(f.tools.join("writes")).unwrap();
        let reason = match stage {
            "before-commit" => "commit not confirmed; inspect local history",
            "before-push" => "push not confirmed; inspect origin before retry",
            "before-request" => "request creation not confirmed; inspect forge",
            _ => unreachable!(),
        };
        for _ in 0..2 {
            assert_eq!(f.run(&f.ship())["reason"], reason);
            assert_eq!(fs::read(&f.path).unwrap(), before);
            assert_eq!(fs::read(f.tools.join("writes")).unwrap(), writes);
        }
    } else {
        assert_eq!(f.run(&f.ship())["step"], "ci");
        f.once();
    }
}

#[test]
fn commit() {
    recovery("ship-github", "commit")
}
#[test]
fn push() {
    recovery("ship-github", "push")
}
#[test]
fn request() {
    recovery("ship-github", "request")
}
#[test]
fn mr() {
    recovery("ship-gitlab", "request")
}
#[test]
fn uncertain_commit() {
    recovery("ship-github", "before-commit")
}
#[test]
fn uncertain_push() {
    recovery("ship-github", "before-push")
}
#[test]
fn uncertain_creation() {
    recovery("ship-gitlab", "before-request")
}

#[test]
fn resume_recover() {
    let f = Fixture::new("resume-github");
    f.interrupt("request");
    let out = f.run(&["resume"]);
    assert_eq!(out["step"], "ci", "{out}");
    f.compare(&out, false);
    f.once();
    let state = f.state();
    assert_eq!(state["session_id"], "new-owner");
    assert_eq!(state["journal"][6]["event_id"], "recover-published-5");
}

#[test]
fn resume_no_intent() {
    let f = Fixture::new("ship-github");
    for _ in 0..2 {
        assert_eq!(f.run(&["resume"])["step"], "publish");
        assert_eq!(f.state()["journal"], f.data["ready"]["journal"]);
        assert!(!f.tools.join("writes").exists());
    }
}

#[test]
fn resume_without_receipt() {
    let f = Fixture::new("ship-github");
    f.interrupt("push");
    fs::remove_file(f.s.root.join(".claude/projects/demo/primary.jsonl")).unwrap();
    let before = f.state();
    for _ in 0..2 {
        assert_eq!(f.run(&["resume"])["step"], "publish");
        assert_eq!(f.state()["publication"], before["publication"]);
        assert_eq!(fs::read(f.tools.join("writes")).unwrap(), b"commit\npush\n");
    }
}

#[test]
fn origin_changed_during_last_remote_read() {
    let f = Fixture::new("ship-github");
    let other = f.other();
    let switch = f.tools.join("switch");
    fs::write(&switch, "").unwrap();
    let out = f.run(&f.ship());
    assert_eq!(
        f.s.git(&["remote", "get-url", "origin"]),
        other.to_str().unwrap()
    );
    assert_eq!(fs::read(f.tools.join("writes")).unwrap(), b"commit\npush\n");
    assert_eq!(out["reason"], "publication_origin_changed");
    assert_eq!(f.state()["publication"]["intent"], "request");
    assert_eq!(f.state()["journal"], f.data["ready"]["journal"]);
    let before = fs::read(&f.path).unwrap();
    fs::remove_file(switch).unwrap();
    f.s.git(&[
        "remote",
        "set-url",
        "origin",
        f.s.root.join("origin.git").to_str().unwrap(),
    ]);
    assert_eq!(
        f.run(&f.ship())["reason"],
        "request creation not confirmed; inspect forge"
    );
    assert_eq!(fs::read(f.tools.join("writes")).unwrap(), b"commit\npush\n");
    assert_eq!(fs::read(&f.path).unwrap(), before);
}

#[test]
fn stale() {
    let f = Fixture::new("ship-github");
    fs::write(f.s.wt.join("product"), "unapproved").unwrap();
    assert_eq!(f.run(&f.ship())["reason"], "stale_snapshot");
    fs::write(f.s.wt.join("product"), "updated").unwrap();
    let mut changed = f.data["ready"].clone();
    changed["config"]["message"] = json!("unapproved");
    save(&f.path, &changed);
    assert_eq!(
        f.run(&f.ship())["reason"],
        "chat_publication_not_authorized"
    );
    fs::write(&f.path, &f.initial).unwrap();
    assert!(!f.tools.join("writes").exists());
}

#[test]
fn private() {
    let f = Fixture::new("ship-github");
    f.s.git(&["add", "-f", ".agents/deliver/plan.md"]);
    assert_eq!(f.run(&f.ship())["reason"], "private files staged");
    assert!(!f.tools.join("writes").exists());
}

#[test]
fn ship_after_publication() {
    let f = Fixture::new("compact-github");
    let out = f.run(&f.event());
    assert_eq!(out["step"], "ci", "{out}");
    let mut args = f.ship();
    args.insert(0, "--compact");
    assert_eq!(out["revision"], 6);
    *args.last_mut().unwrap() = "6";
    let out = f.run(&args);
    assert_eq!(out["ci_status"], "running", "{out}");
    f.compare(&out, false);
    f.once();
}

#[test]
fn lost_reply() {
    let f = Fixture::new("ship-github");
    fs::write(f.tools.join("lost"), "").unwrap();
    assert_eq!(
        f.run(&f.ship())["reason"],
        "gh pr failed; verify remote state"
    );
    assert_eq!(f.state()["publication"]["intent"], "request");
    assert_eq!(f.run(&f.ship())["step"], "ci");
    f.once();
}

#[test]
fn verified_before_journal() {
    let f = Fixture::new("ship-github");
    f.interrupt("verified");
    let state = f.state();
    assert_eq!(state["publication"].get("intent"), Some(&Value::Null));
    assert_eq!(state["publication"]["mr_id"], "42");
    assert_eq!(state["journal"], f.data["ready"]["journal"]);
    assert_eq!(f.run(&f.ship())["step"], "ci");
    f.once();
}

#[test]
fn remote_disappears() {
    let f = Fixture::new("ship-github");
    f.interrupt("request");
    f.s.git(&[
        "--git-dir=../origin.git",
        "update-ref",
        "-d",
        "refs/heads/feature/demo",
    ]);
    for _ in 0..2 {
        assert_eq!(
            f.run(&f.ship())["reason"],
            "push not confirmed; inspect origin before retry"
        );
    }
    assert_eq!(
        fs::read(f.tools.join("writes")).unwrap(),
        b"commit\npush\nrequest\n"
    );
    assert_eq!(f.state()["journal"], f.data["ready"]["journal"]);
}
