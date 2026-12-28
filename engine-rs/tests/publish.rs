//! Production binary, including terminal interaction and manual PR/MR verification.
#![cfg(not(feature = "legacy-compat"))]
mod common;
use common as test_sandbox;
#[path = "publish/fixture.rs"]
mod fixture;
#[path = "common/bounded.rs"]
mod test_bounded;
#[path = "common/hash.rs"]
mod test_hash;

use fixture::Fixture;
use serde_json::{json, Value};
use std::{
    fs,
    io::{Read, Write},
    os::fd::FromRawFd,
    process::{Child, Stdio},
    time::{Duration, Instant},
};

impl Fixture {
    fn cli(&self, args: &[&str], code: i32) -> Value {
        let mut cmd = self.s.command(args);
        self.configure(&mut cmd);
        let out = test_bounded::output(&mut cmd, 45);
        assert_eq!(out.status.code(), Some(code), "{args:?} {out:?}");
        serde_json::from_slice(if code == 0 { &out.stdout } else { &out.stderr }).unwrap()
    }
    fn untouched(&self) {
        assert_eq!(fs::read(&self.path).unwrap(), self.initial);
        assert!(!self.tools.join("writes").exists());
    }
}

#[test]
fn publish_denied() {
    let f = Fixture::new("terminal-github");
    for (args, reason) in [
        (f.ship(), "chat_publication_not_authorized"),
        (f.event(), "operator_terminal_required"),
    ] {
        assert_eq!(f.cli(&args, 1)["reason"], reason);
        f.untouched();
    }
}

#[test]
fn publish_no_injected_receipt() {
    let f = Fixture::new("ship-github");
    // Unlike the isolated account in publication_replay, the shipped CLI
    // must not use a transcript from a caller-selected HOME.
    assert_eq!(
        f.cli(&f.ship(), 1)["reason"],
        "chat_publication_not_authorized"
    );
    for args in [
        [f.ship(), vec!["--polls", "241"]].concat(),
        [vec!["--shadow"], f.ship()].concat(),
    ] {
        assert_eq!(f.cli(&args, 1)["reason"], "invalid_ship_options");
    }
    f.untouched();
}

struct Session(Child);
impl Drop for Session {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn terminal(f: &Fixture, switch: bool) -> Value {
    let (mut master, mut slave) = (-1, -1);
    // SAFETY: successful openpty returns two distinct owned descriptors.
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
        assert_eq!(libc::fcntl(master, libc::F_SETFL, libc::O_NONBLOCK), 0);
        (fs::File::from_raw_fd(master), fs::File::from_raw_fd(slave))
    };
    let mut cmd = f.s.command(&f.event());
    f.configure(&mut cmd);
    let mut child = Session(
        cmd.stdin(slave.try_clone().unwrap())
            .stderr(slave)
            .stdout(Stdio::piped())
            .spawn()
            .unwrap(),
    );
    let start = Instant::now();
    let mut display = String::new();
    let answer = format!("published {}", f.data["token"].as_str().unwrap());
    let mut sent = false;
    loop {
        let mut buf = [0; 4096];
        if let Ok(n) = tty.read(&mut buf) {
            display.push_str(&String::from_utf8_lossy(&buf[..n]));
        }
        if !sent && display.contains(&answer) {
            if switch {
                f.s.git(&[
                    "remote",
                    "set-url",
                    "origin",
                    f.s.root.join("other.git").to_str().unwrap(),
                ]);
            }
            writeln!(tty, "{answer}").unwrap();
            sent = true;
        }
        if let Some(status) = child.0.try_wait().unwrap() {
            assert_eq!(status.code(), Some(i32::from(switch)), "{display}");
            if !switch || display.contains("publication_origin_changed") {
                assert!(sent);
                let mut out = Vec::new();
                child
                    .0
                    .stdout
                    .take()
                    .unwrap()
                    .read_to_end(&mut out)
                    .unwrap();
                if switch {
                    assert!(out.is_empty());
                    return Value::Null;
                }
                return serde_json::from_slice(&out).unwrap();
            }
        }
        assert!(
            start.elapsed() < Duration::from_secs(45),
            "timeout {display}"
        );
        std::thread::sleep(Duration::from_millis(10));
    }
}

#[test]
fn publish_terminal() {
    let f = Fixture::new("terminal-github");
    let out = terminal(&f, false);
    f.compare(&out, false);
    f.once();
    assert_eq!(f.cli(&f.event(), 0)["duplicate"], true);
    f.once();
}

#[test]
fn publish_terminal_origin_changed_while_confirming() {
    let f = Fixture::new("terminal-github");
    let other = f.other();
    let index = f.s.git(&["write-tree"]);
    terminal(&f, true);
    f.untouched();
    assert_eq!(index, f.s.git(&["write-tree"]));
    assert_eq!(
        f.s.git(&["rev-parse", "HEAD"]),
        f.data["base"].as_str().unwrap()
    );
    for origin in [other, f.s.root.join("origin.git")] {
        assert_eq!(
            f.s.git(&[
                "ls-remote",
                origin.to_str().unwrap(),
                "refs/heads/feature/demo"
            ]),
            ""
        );
    }
}

fn manual(name: &str) {
    let f = Fixture::new(name);
    let s = &f.s;
    s.git(&["add", "product"]);
    let status = std::process::Command::new(s.root.join("tools/git").canonicalize().unwrap())
        .env_clear()
        .current_dir(&s.wt)
        .env("HOME", &s.root)
        .env("GIT_CONFIG_NOSYSTEM", "1")
        .env("GIT_AUTHOR_DATE", "2025-01-01T00:00:00Z")
        .env("GIT_COMMITTER_DATE", "2025-01-01T00:00:00Z")
        .args([
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.org",
            "commit",
            "-qm",
            "operator",
        ])
        .output()
        .unwrap();
    assert!(status.status.success(), "{status:?}");
    s.git(&["push", "origin", "HEAD:refs/heads/feature/demo"]);
    let head = s.git(&["rev-parse", "HEAD"]);
    let mut args = f.event();
    args.extend(["--mr-id", "42"]);
    f.untouched();
    let github = name == "manual-github";
    let same = if github {
        json!({"number":42,"headRefOid":head,"isCrossRepository":false})
    } else {
        json!({"iid":42,"sha":head,"source_project_id":1,"target_project_id":1})
    };
    let mut fork = same.clone();
    if github {
        fork["isCrossRepository"] = json!(true)
    } else {
        fork["source_project_id"] = json!(2)
    }
    let mut stale = same.clone();
    stale["headRefOid"] = f.data["base"].clone();
    stale["sha"] = f.data["base"].clone();
    let override_path = f.tools.join("override");
    for (rows, reason) in [
        (json!([same, same]), "ambiguous pull requests"),
        (json!([fork]), "unexpected request"),
        (json!([stale]), "request head mismatch"),
    ] {
        fs::write(&override_path, format!("{rows}\n")).unwrap();
        assert_eq!(f.cli(&args, 1)["reason"], reason);
        f.untouched();
    }
    fs::remove_file(override_path).unwrap();
    fs::write(f.tools.join("created"), "gate-change\n").unwrap();
    assert_eq!(f.cli(&args, 1)["reason"], "missing request labels");
    f.untouched();
    fs::write(f.tools.join("created"), "gate-change,team one\n").unwrap();
    let out = f.cli(&args, 0);
    f.compare(&out, true);
    let before = fs::read(&f.path).unwrap();
    s.git(&["remote", "set-url", "origin", "other.git"]);
    let ci = [
        "event",
        "ci",
        "--id",
        "sample",
        "--flow",
        out["flow_id"].as_str().unwrap(),
        "--rev",
        "6",
    ];
    assert_eq!(f.cli(&ci, 1)["reason"], "publication_origin_changed");
    assert_eq!(fs::read(&f.path).unwrap(), before);
    assert!(!f.tools.join("writes").exists());
    f.s.assert_main_intact();
}
#[test]
fn publish_operator_pr() {
    manual("manual-github")
}
#[test]
fn publish_operator_mr() {
    manual("manual-gitlab")
}
