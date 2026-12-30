//! B1 B2 operator_policy | B3 revoke_generation, inactive_decision_audited
//! B4 B5 stale_and_untrusted, markdown_and_pagination, race_and_recover
//! B6 B9 race_and_recover | B7 reject_overrides_and_early_decision
//! B8 host_dispatch_instructions | B10 delayed_major_decisions, missing_mapping_blocks
//! B11 inactive_decision_audited, light_to_verified_open_pr
//! B12 blocked_releases_slot, skipped_required_check | B13 late_edit_stops_ship
//! B14 uncertain_creation_never_repeats | B15 light_to_verified_open_pr
//! B16 explicit_rearm | U1 ordinary_linked_checkout
//! U2 delayed_major_decisions, missing_mapping_blocks, skipped_required_check
//! U3 late_edit_stops_ship | U4 light_to_verified_open_pr
//! Synthetic GitHub repository. No inherited credentials, Python or network.

use serde_json::{json, Value};
use std::{
    fs::{self, File},
    io::{Read, Write},
    os::unix::{
        fs::{symlink, PermissionsExt},
        io::FromRawFd,
    },
    path::{Path, PathBuf},
    process::{Command, Output, Stdio},
    time::{Duration, Instant},
};

const ENGINE: &str = env!("CARGO_BIN_EXE_deliver-engine");
const CLAIM: &[&str] = &["ready", "claim"];
const POLICY: &[&str] = &["ready", "authorize", "--policy", "../policy.json"];
const BODY: &str = "## Acceptance criteria\n- Keep $(touch ticket-executed) literal";

struct Fixture(PathBuf);

impl Drop for Fixture {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}

fn success(out: Output) -> String {
    assert!(out.status.success(), "{out:?}");
    String::from_utf8(out.stdout).unwrap().trim().to_owned()
}

fn run(cmd: &mut Command) -> Value {
    serde_json::from_str(&success(cmd.output().unwrap())).unwrap()
}

fn denied(cmd: &mut Command) -> String {
    let output = cmd.output().unwrap();
    assert!(matches!(output.status.code(), Some(1 | 2)), "{output:?}");
    let reason = String::from_utf8(output.stderr).unwrap();
    assert!(!reason.is_empty());
    reason
}

fn policy() -> Value {
    json!({
        "version":1,"repository":"example/widgets","base":"main",
        "expires_at":"2099-01-01T00:00:00Z","max_parallel_tasks":1,
        "trusted_labelers":["maintainer"], "templates":{"patch":{
            "class":"patch","route":"light","order":"code-first",
            "allowed_paths":["src","tests"],"forbidden_paths":["src/private"],
            "config":{"product":["src"],"tests":["tests"],"test":["sh","-c", r#"test -f tests/widget && test -f src/widget || exit 1; if [ -n "$DELIVER_TEST_REPORT" ]; then echo '<testsuite><testcase name="widget" file="tests/widget"/></testsuite>' > "$DELIVER_TEST_REPORT"; fi"#],
            "auto_publish":true,"message":"fix: widgets","labels":[],"required_checks":["unit"]}
        }}
    })
}

impl Fixture {
    fn cmd(&self, program: &str) -> Command {
        let mut c = Command::new(program);
        c.env_clear()
            .env("HOME", &self.0)
            .env("TMPDIR", &self.0)
            .env("PATH", self.0.join("bin"))
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .env("GIT_ALLOW_PROTOCOL", "file")
            .env("GIT_TERMINAL_PROMPT", "0")
            .current_dir(self.0.join("repo"));
        c
    }

    fn engine(&self, args: &[&str]) -> Command {
        let mut c = self.cmd(ENGINE);
        c.env("DELIVER_SESSION_ID", "fixture-session");
        c.args(args);
        c
    }

    fn git(&self, args: &[&str]) -> String {
        success(self.cmd("git").args(args).output().unwrap())
    }

    fn write(&self, file: &str, value: Value) {
        fs::write(self.0.join(file), value.to_string()).unwrap();
    }

    fn issue(&self, n: u32, actor: &str) -> Value {
        let issue = json!({"number":n,"id":n,"state":"open","title":"Widgets","body":BODY,
            "html_url":format!("https://github.com/example/widgets/issues/{n}"),
            "created_at":"2025-01-01T00:00:00Z","updated_at":"2025-01-03T00:00:00Z",
            "labels":[{"name":"deliver-template:patch"},{"name":"agent-ready"}]});
        self.write(&format!("issue{n}"), issue.clone());
        self.write(
            &format!("events{n}"),
            json!([
                {"id":1,"event":"labeled","label":{"name":"deliver-template:patch"},
                 "actor":{"login":"maintainer"},"created_at":"2025-01-01T01:00:00Z"},
                {"id":2,"event":"labeled","label":{"name":"agent-ready"},
                 "actor":{"login":actor},"created_at":"2025-01-03T00:00:00Z"}
            ]),
        );
        issue
    }

    fn new() -> Self {
        let root = success(Command::new("mktemp").args(["-d"]).output().unwrap());
        let f = Self(Path::new(&root).canonicalize().unwrap());
        for d in ["repo", "bin"] {
            fs::create_dir(f.0.join(d)).unwrap();
        }
        for tool in ["true", "sh", "cat", "touch"] {
            let path = Path::new("/usr/bin").join(tool);
            symlink(
                if path.exists() {
                    path
                } else {
                    Path::new("/bin").join(tool)
                },
                f.0.join("bin").join(tool),
            )
            .unwrap();
        }
        let git = f.0.join("bin/git");
        fs::write(
            &git,
            r#"#!/bin/sh
case "$1" in
fetch)
  [ -f "$HOME/allow-fetch" ] || exit 1
  for ref do :; done
  exec /usr/bin/git fetch --no-tags --no-write-fetch-head --no-recurse-submodules --no-auto-maintenance --refmap= "$HOME/bare" "$ref";;
ls-remote) for ref do :; done; exec /usr/bin/git ls-remote --refs "$HOME/bare" "$ref";;
push)
  [ "$2" = origin ] || exit 1
  shift 2
  if [ -f "$HOME/race" ]; then
    /usr/bin/git --git-dir="$HOME/bare" update-ref "${1#*:}" refs/heads/main || exit 1
  fi
  /usr/bin/git push "$HOME/bare" "$@" || exit 1
  if [ -f "$HOME/pr" ]; then /usr/bin/git rev-parse HEAD > "$HOME/pr"; fi
  exit 0;;
esac
exec /usr/bin/git "$@"
"#,
        )
        .unwrap();
        fs::set_permissions(git, fs::Permissions::from_mode(0o700)).unwrap();
        let gh = f.0.join("bin/gh");
        fs::write(&gh,r#"#!/bin/sh
set -eu
echo "$*" >> "$HOME/trace"
case "$*" in
  "pr create"*) /usr/bin/git rev-parse HEAD > "$HOME/pr"; if [ -f "$HOME/lost" ]; then exit 1; fi; echo https://github.com/example/widgets/pull/9 ;;
  "pr list"*) if [ -f "$HOME/pr" ] && [ ! -f "$HOME/lost" ]; then
        printf '[{"number":9,"headRefOid":"%s","isCrossRepository":false}]' "$(cat "$HOME/pr")"
      else echo '[]'; fi ;;
  "pr view"*) printf '{"url":"https://github.com/example/widgets/pull/9","state":"OPEN","headRefName":"%s","baseRefName":"main","isCrossRepository":false,"headRefOid":"%s","labels":[],"statusCheckRollup":[{"name":"unit","status":"COMPLETED","conclusion":"SUCCESS"}]}' "$(/usr/bin/git branch --show-current)" "$(cat "$HOME/pr")";;
  *"graphql"*"pullRequest"*) printf '{"data":{"repository":{"pullRequest":{"headRefOid":"%s","baseRefName":"main","baseRef":{"branchProtectionRule":null}}}}}' "$(cat "$HOME/pr")" ;;
  *"/rules/"*|"run list"*) echo '[]' ;;
  *"graphql"*) cat "$HOME/edit" ;;
  *"/labels"*) echo 'unavailable' >&2; exit 1 ;;
  *"/events"*) for a in "$@"; do case "$a" in
      */issues/*/events*) n="${a#*/issues/}"; cat "$HOME/events${n%%/*}"; exit;; esac; done; exit 2 ;;
  *"/issues/"*) for a in "$@"; do case "$a" in
      */issues/*) n="${a#*/issues/}"; cat "$HOME/issue${n%%\?*}"; exit;; esac; done; exit 2 ;;
  *"/issues"*) cat "$HOME/issues" ;;
  *) exit 2 ;;
esac
"#).unwrap();
        fs::set_permissions(gh, fs::Permissions::from_mode(0o700)).unwrap();
        f.git(&["init", "-b", "main"]);
        f.git(&["config", "user.name", "Test"]);
        f.git(&["config", "user.email", "fixture@example.org"]);
        fs::write(f.0.join("repo/.gitignore"), ".agents/\n").unwrap();
        f.git(&["add", ".gitignore"]);
        f.git(&["commit", "-m", "base"]);
        f.git(&[
            "remote",
            "add",
            "origin",
            "https://github.com/example/widgets.git",
        ]);
        f.git(&["clone", "--bare", ".", "../bare"]);
        f.git(&["update-ref", "refs/remotes/origin/main", "HEAD"]);
        f.write("policy.json", policy());
        f.write(
            "issues",
            json!([
                f.issue(4, "maintainer"),
                f.issue(1, "stranger"),
                f.issue(2, "maintainer")
            ]),
        );
        f.edited("2025-01-02T00:00:00Z");
        f
    }

    fn edited(&self, stamp: &str) {
        self.write(
            "edit",
            json!({"data":{"repository":{"issue":{"lastEditedAt":stamp}}}}),
        );
    }

    // Only the synthetic repository policy is ever fed to this terminal.
    fn terminal(&self, correct: bool) -> String {
        self.prompt(correct, correct, || {})
    }

    fn prompt(&self, correct: bool, accepted: bool, mut before_reply: impl FnMut()) -> String {
        assert_eq!(
            self.git(&["remote", "get-url", "origin"]),
            "https://github.com/example/widgets.git"
        );
        let (mut master, mut slave) = (-1, -1);
        // SAFETY: openpty returns two distinct owned descriptors on success.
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
            (File::from_raw_fd(master), File::from_raw_fd(slave))
        };
        let mut child = self
            .engine(POLICY)
            .stdin(slave.try_clone().unwrap())
            .stderr(slave.try_clone().unwrap())
            .stdout(slave)
            .spawn()
            .unwrap();
        let start = Instant::now();
        let mut display = String::new();
        let mut sent = false;
        loop {
            let mut buf = [0; 4096];
            if let Ok(n) = tty.read(&mut buf) {
                display.push_str(&String::from_utf8_lossy(&buf[..n]));
            }
            if !sent {
                if let Some(line) = display
                    .split_terminator('\n')
                    .map(str::trim)
                    .find(|s| s.starts_with("approve ") && s.split_whitespace().count() == 2)
                {
                    before_reply();
                    writeln!(tty, "{}", if correct { line } else { "wrong" }).unwrap();
                    sent = true;
                }
            }
            if let Some(status) = child.try_wait().unwrap() {
                assert!(sent && status.success() == accepted, "{display}");
                return display;
            }
            if start.elapsed() > Duration::from_secs(10) {
                let _ = child.kill();
                let _ = child.wait();
                panic!("terminal timeout {display}");
            }
            std::thread::sleep(Duration::from_millis(10));
        }
    }

    fn authorized() -> Self {
        let f = Self::new();
        f.terminal(true);
        f
    }
}

#[test]
fn ready_requires_explicit_grant() {
    let f = Fixture::new();
    let help = run(&mut f.engine(&["ready", "--help"]));
    for action in ["authorize", "claim", "decide", "revoke"] {
        assert!(help["ready"].as_array().unwrap().iter().any(|entry| entry
            .as_str()
            .unwrap()
            .split_whitespace()
            .next()
            == Some(action)));
    }
    assert!(
        denied(&mut f.engine(&["--shadow", "ready", "claim"])).contains("native_enforce_required")
    );
    assert!(!f.0.join(".config/deliver/ready").exists());
    assert!(denied(&mut f.engine(CLAIM)).contains("authorization_required"));
    assert!(!f.0.join("trace").exists());
}

#[test]
fn operator_policy() {
    let f = Fixture::new();
    let terminal = denied(&mut f.engine(POLICY));
    f.terminal(false);
    denied(&mut f.engine(CLAIM));
    let display = f.terminal(true);
    for field in [
        "example/widgets",
        "2099-01-01",
        "maintainer",
        "max_parallel_tasks",
        "src/private",
        "unit",
        "labels",
        "true",
    ] {
        assert!(display.contains(field), "{display}");
    }
    for (path, bad) in [
        ("/version", json!(2)),
        ("/max_parallel_tasks", json!(0)),
        ("/expires_at", json!("2000-01-01T00:00:00Z")),
        ("/repository", json!("wrong/repo")),
        ("/templates/patch/config/labels", json!(["skip-ci"])),
        ("/templates/patch/allowed_paths", json!(["src/../other"])),
        ("/templates/patch/config/required_checks", json!([])),
    ] {
        let mut p = policy();
        *p.pointer_mut(path).unwrap() = bad;
        f.write("policy.json", p);
        assert_ne!(denied(&mut f.engine(POLICY)), terminal, "{path}");
    }
    for field in [r#""version":1"#, r#""merge":true"#, r#""unknown":0"#] {
        let bad = policy()
            .to_string()
            .replacen('{', &format!("{{{field},"), 1);
        fs::write(f.0.join("policy.json"), bad).unwrap();
        assert_ne!(denied(&mut f.engine(POLICY)), terminal);
    }
    assert_eq!(run(&mut f.engine(CLAIM))["status"], "claimed");
}

#[test]
fn stale_and_untrusted() {
    let f = Fixture::authorized();
    f.edited("2025-01-03T00:00:00Z");
    let empty = run(&mut f.engine(CLAIM));
    assert_eq!(empty["status"], "empty");
    assert_ne!(empty, json!({"status":"empty"}));
    f.edited("2025-01-02T00:00:00Z");
    let mut invalid = f.issue(3, "maintainer");
    invalid["body"] = json!("## Acceptance criteria\n\n## Notes\nnot acceptance");
    f.write("issue3", invalid.clone());
    f.write("issues", json!([invalid, f.issue(1, "stranger")]));
    assert_eq!(run(&mut f.engine(CLAIM))["status"], "empty");
}

#[test]
fn race_and_recover() {
    let f = Fixture::authorized();
    f.git(&["worktree", "add", "-b", "other", "../other"]);
    let child = f
        .engine(CLAIM)
        .current_dir(f.0.join("other"))
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let first = run(&mut f.engine(CLAIM));
    let second: Value = serde_json::from_str(&success(child.wait_with_output().unwrap())).unwrap();
    let (a, b) = if first["status"] == "claimed" {
        (first, second)
    } else {
        (second, first)
    };
    assert_eq!(b["status"], "busy");
    assert_eq!(a["status"], "claimed");
    assert_eq!(a["number"], 2);
    assert_eq!(a["body"], BODY);
    assert_eq!(a["title"], "Widgets");
    assert_eq!(a["url"], "https://github.com/example/widgets/issues/2");
    assert_eq!(a["template"], "patch");
    assert_eq!(a["base_sha"], f.git(&["rev-parse", "HEAD"]));
    for field in ["branch", "worktree", "digest", "claim_id"] {
        assert!(!a[field].as_str().unwrap().is_empty());
    }
    assert!(!f.0.join("repo/ticket-executed").exists());
    let id = a["claim_id"].as_str().unwrap();
    let recovered = run(&mut f.engine(&["ready", "resume", "--claim", id]));
    assert_eq!(recovered["claim_id"], id);
    assert_eq!(recovered["worktree"], a["worktree"]);
    assert!(run(&mut f.engine(&["ready", "status"]))
        .to_string()
        .contains(id));
    assert_eq!(run(&mut f.engine(CLAIM))["status"], "busy");
}

fn checkout(f: &Fixture, a: &Value) -> PathBuf {
    let wt = PathBuf::from(a["worktree"].as_str().unwrap());
    assert!(wt.starts_with(&f.0));
    f.git(&[
        "worktree",
        "add",
        "-b",
        a["branch"].as_str().unwrap(),
        wt.to_str().unwrap(),
        a["base_sha"].as_str().unwrap(),
    ]);
    fs::create_dir_all(wt.join(".agents/deliver")).unwrap();
    fs::write(wt.join(".agents/deliver/plan.md"), BODY).unwrap();
    wt
}

#[test]
fn revoke_even_when_flow_is_unreadable() {
    let f = Fixture::authorized();
    let claim = run(&mut f.engine(CLAIM));
    let id = claim["claim_id"].as_str().unwrap();
    let queue = fs::read_dir(f.0.join(".config/deliver/ready"))
        .unwrap()
        .next()
        .unwrap()
        .unwrap()
        .path();
    let flow = queue.join(format!("flow-{id}.json"));
    fs::write(&flow, b"damaged").unwrap();
    let trace = fs::read(f.0.join("trace")).unwrap();
    assert_eq!(
        run(&mut f.engine(&["ready", "revoke"]))["status"],
        "revoked"
    );
    assert!(denied(&mut f.engine(CLAIM)).contains("authorization_required"));
    assert_eq!(fs::read(flow).unwrap(), b"damaged");
    assert_eq!(fs::read(f.0.join("trace")).unwrap(), trace);
}

#[test]
fn revoke_generation() {
    let f = Fixture::authorized();
    let a = run(&mut f.engine(CLAIM));
    let wt = checkout(&f, &a);
    let id = a["claim_id"].as_str().unwrap();
    run(&mut f.engine(&["ready", "revoke"]));
    denied(&mut f.engine(CLAIM));
    f.terminal(true);
    denied(
        f.engine(&["init", "--claim", id, "--host", "test"])
            .current_dir(wt),
    );
}

#[test]
fn blocked_releases_slot() {
    let f = Fixture::authorized();
    let a = run(&mut f.engine(CLAIM));
    let id = a["claim_id"].as_str().unwrap();
    run(&mut f.engine(&["ready", "block", "--claim", id, "--reason", "ambiguous"]));
    let status = run(&mut f.engine(&["ready", "status"])).to_string();
    for field in ["needs-human", "ambiguous", id, "sync"] {
        assert!(status.contains(field), "{status}");
    }
    assert_eq!(run(&mut f.engine(CLAIM))["number"], 4);
}

fn action(f: &Fixture, wt: &Path, s: &Value, args: &[&str], id: &str) -> Command {
    let mut cmd = f.engine(args);
    cmd.current_dir(wt).args([
        "--flow",
        s["flow_id"].as_str().unwrap(),
        "--rev",
        &s["revision"].to_string(),
    ]);
    if !id.is_empty() {
        cmd.args(["--id", id]);
    }
    cmd
}

fn start(f: &Fixture) -> (PathBuf, Value) {
    let a = run(&mut f.engine(CLAIM));
    let wt = checkout(f, &a);
    let id = a["claim_id"].as_str().unwrap();
    let init = ["init", "--claim", id, "--host", "test"];
    let s = run(f.engine(&init).current_dir(&wt));
    assert_eq!(s["step"], "implement");
    (wt, s)
}

#[test]
fn reject_overrides_and_early_decision() {
    let f = Fixture::authorized();
    let a = run(&mut f.engine(CLAIM));
    let wt = checkout(&f, &a);
    let id = a["claim_id"].as_str().unwrap();
    let init = ["init", "--claim", id, "--host", "test"];
    denied(&mut f.engine(&init));
    denied(f.engine(&init).args(["--route", "light"]).current_dir(&wt));
    let f = Fixture::authorized();
    let (wt, s) = start(&f);
    denied(&mut action(&f, &wt, &s, &["ready", "decide"], "early"));
}

fn reviewed(f: &Fixture) -> (PathBuf, Value) {
    let (wt, s) = start(f);
    finish_review(f, wt, s, true)
}

fn finish_review(f: &Fixture, wt: PathBuf, mut s: Value, mapped: bool) -> (PathBuf, Value) {
    for step in ["implement", "tests", "green", "review"] {
        assert_eq!(s["step"], step);
        if matches!(step, "implement" | "tests") {
            let dir = wt.join(if step == "implement" { "src" } else { "tests" });
            fs::create_dir(&dir).unwrap();
            fs::write(dir.join("widget"), "new\n").unwrap();
        }
        if step == "green" && mapped {
            let mut matrix = run(f.engine(&["matrix", "--template"]).current_dir(&wt));
            matrix["format"] = json!("junit");
            let rows = matrix["requirements"].as_array_mut().unwrap();
            if rows.is_empty() {
                rows.push(json!({"id":"P1"}));
            }
            for row in rows {
                row["tests"] = json!(["widget"]);
            }
            fs::write(wt.join(".agents/deliver/matrix.json"), matrix.to_string()).unwrap();
        }
        if step == "review" {
            reports(&wt, &s);
        }
        s = run(&mut action(f, &wt, &s, &["event", step], step));
    }
    assert_eq!(s["step"], "gate_b");
    (wt, s)
}

#[test]
fn replaced_review_stops_ship_even_with_same_verdict() {
    let f = Fixture::authorized();
    let (wt, s) = reviewed(&f);
    let next = run(&mut action(&f, &wt, &s, &["ready", "decide"], "decision"));
    let file = fs::read_dir(wt.join(".agents/deliver/reports"))
        .unwrap()
        .map(|entry| entry.unwrap().path())
        .find(|path| {
            path.ends_with(format!(
                "{}-{}-deliver-correctness-reviewer.json",
                s["flow_id"].as_str().unwrap(),
                s["revision"].as_u64().unwrap() - 1
            ))
        })
        .unwrap();
    let mut report: Value = serde_json::from_slice(&fs::read(&file).unwrap()).unwrap();
    assert_eq!(report["verdict"], "NO_OBJECTIONS");
    report["deviations"] = json!(["new deviation"]);
    fs::write(&file, report.to_string()).unwrap();
    let error = denied(&mut action(&f, &wt, &next, &["ship"], ""));
    assert!(error.contains("review_artifact_changed"), "{error}");
    assert!(!f.0.join("pr").exists());
}

#[test]
fn changed_origin_stops_claim_after_gate_b() {
    let f = Fixture::authorized();
    let (wt, s) = reviewed(&f);
    let next = run(&mut action(&f, &wt, &s, &["ready", "decide"], "decision"));
    f.git(&[
        "remote",
        "set-url",
        "origin",
        "https://github.com/example/other.git",
    ]);
    denied(&mut action(&f, &wt, &next, &["ship"], ""));
    assert!(!f.0.join("pr").exists());
    assert_eq!(
        f.git(&["rev-parse", "HEAD"]),
        success(
            f.cmd("git")
                .current_dir(wt)
                .args(["rev-parse", "HEAD"])
                .output()
                .unwrap()
        )
    );
}

#[test]
fn late_edit_stops_ship() {
    let f = Fixture::authorized();
    let (wt, s) = reviewed(&f);
    let next = run(&mut action(&f, &wt, &s, &["ready", "decide"], "decision"));
    fs::write(wt.join("src/widget"), "unreviewed\n").unwrap();
    denied(&mut action(&f, &wt, &next, &["ship"], ""));
    assert!(!f.0.join("pr").exists());
    assert_eq!(
        f.git(&["rev-parse", "HEAD"]),
        success(
            f.cmd("git")
                .current_dir(wt)
                .args(["rev-parse", "HEAD"])
                .output()
                .unwrap()
        )
    );
}

#[test]
fn light_to_verified_open_pr() {
    let f = Fixture::authorized();
    let (wt, s) = reviewed(&f);
    let decide = || action(&f, &wt, &s, &["ready", "decide"], "decision");
    let next = run(&mut decide());
    assert_eq!(next["step"], "publish");
    assert_eq!(next["revision"], s["revision"].as_u64().unwrap() + 1);
    let replay = run(&mut decide());
    assert_eq!(replay["revision"], next["revision"]);
    let done = run(action(&f, &wt, &next, &["ship"], "").args(["--polls", "1"]));
    assert_eq!(done["step"], "done");
    let sha = fs::read_to_string(f.0.join("pr")).unwrap();
    let status = run(&mut f.engine(&["ready", "status"])).to_string();
    assert!(
        status.contains(sha.trim()) && status.contains("https://github.com/example/widgets/pull/9"),
        "{status}"
    );
    let trace = fs::read_to_string(f.0.join("trace")).unwrap();
    assert_eq!(
        trace
            .lines()
            .filter(|l| l.starts_with("pr create "))
            .count(),
        1
    );
    for forbidden in [
        "pr merge",
        "pr review",
        "--auto",
        "enqueue",
        "mergePullRequest",
    ] {
        assert!(!trace.contains(forbidden), "{trace}");
    }
    assert_eq!(run(&mut f.engine(CLAIM))["number"], 4);
}

#[test]
fn uncertain_creation_never_repeats() {
    let f = Fixture::authorized();
    let (wt, s) = reviewed(&f);
    let next = run(&mut action(&f, &wt, &s, &["ready", "decide"], "decision"));
    fs::write(f.0.join("lost"), "hide newly created PR and lose response").unwrap();
    for _ in 0..2 {
        denied(&mut action(&f, &wt, &next, &["ship"], ""));
    }
    assert!(f.0.join("pr").exists());
    let trace = fs::read_to_string(f.0.join("trace")).unwrap();
    assert_eq!(
        trace
            .lines()
            .filter(|l| l.starts_with("pr create "))
            .count(),
        1
    );
}

fn reports(wt: &Path, s: &Value) {
    let reports = s["reports"].as_object().unwrap();
    assert!(!reports.is_empty());
    for (role, file) in reports {
        if role == "deliver-spec-linter" {
            continue;
        }
        let mut report = s["report_fields"].clone();
        report["reviewer"] = json!(role);
        report["verdict"] = json!("NO_OBJECTIONS");
        report["issues"] = json!([]);
        let path = wt.join(file.as_str().unwrap());
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, report.to_string()).unwrap();
    }
}

#[test]
fn delayed_major_decisions() {
    let f = Fixture::new();
    let mut p = policy();
    p["templates"]["patch"]["class"] = json!("major");
    p["templates"]["patch"]["route"] = json!("spec");
    f.write("policy.json", p);
    f.terminal(true);
    let a = run(&mut f.engine(CLAIM));
    let wt = checkout(&f, &a);
    let mut s = run(f
        .engine(&[
            "init",
            "--claim",
            a["claim_id"].as_str().unwrap(),
            "--host",
            "test",
        ])
        .current_dir(&wt));
    assert_eq!(s["step"], "spec");
    fs::write(wt.join(".agents/deliver/spec.md"),"# Widgets\n## Goal\nCreate widget\n## Context\nFixture\n## Behaviour\n- B1 WHEN installed THE SYSTEM SHALL include widget.\n## Unchanged\n- U1 WHILE installed THE SYSTEM SHALL preserve Git metadata.\n## Code impact\nCreate src/widget and tests/widget.\n## Non-goals\nDeployment\n## Decisions\nUse files\n## Open questions\nNone\n").unwrap();
    s = run(&mut action(&f, &wt, &s, &["event", "spec"], "spec"));
    assert_eq!(s["step"], "spec_review");
    reports(&wt, &s);
    s = run(&mut action(
        &f,
        &wt,
        &s,
        &["event", "spec_review"],
        "spec_review",
    ));
    assert_eq!(s["step"], "gate_a", "{s}");
    std::thread::sleep(Duration::from_millis(1100));
    s = run(&mut action(&f, &wt, &s, &["ready", "decide"], "gate_a"));
    let (wt, s) = finish_review(&f, wt, s, true);
    std::thread::sleep(Duration::from_millis(1100));
    let next = run(&mut action(&f, &wt, &s, &["ready", "decide"], "gate_b"));
    std::thread::sleep(Duration::from_millis(1100));
    let done = run(action(&f, &wt, &next, &["ship"], "").args(["--polls", "1"]));
    assert_eq!(done["step"], "done");
}

#[test]
fn missing_mapping_blocks() {
    let f = Fixture::authorized();
    let (wt, s) = start(&f);
    let (wt, s) = finish_review(&f, wt, s, false);
    assert!(
        denied(&mut action(&f, &wt, &s, &["ready", "decide"], "no_mapping"))
            .contains("missing_matrix")
    );
    let status = run(&mut f.engine(&["ready", "status"])).to_string();
    assert!(
        status.contains("needs-human") && status.contains("missing_matrix"),
        "{status}"
    );
    assert!(!f.0.join("pr").exists());
}

#[test]
fn skipped_required_check() {
    let f = Fixture::authorized();
    let (wt, s) = reviewed(&f);
    let next = run(&mut action(&f, &wt, &s, &["ready", "decide"], "decision"));
    let gh = f.0.join("bin/gh");
    let mock=fs::read_to_string(&gh).unwrap().replace(r#""name":"unit","status":"COMPLETED","conclusion":"SUCCESS""#,r#""name":"unit","status":"COMPLETED","conclusion":"SKIPPED"},{"name":"other","status":"COMPLETED","conclusion":"SUCCESS""#);
    fs::write(gh, mock).unwrap();
    let ship = run(action(&f, &wt, &next, &["ship"], "").args(["--polls", "1"]));
    assert_ne!(ship["step"], "done");
    let status = run(&mut f.engine(&["ready", "status"])).to_string();
    assert!(
        status.contains("needs-human") && status.contains("required_check_skipped"),
        "{status}"
    );
    assert_eq!(run(&mut f.engine(CLAIM))["number"], 4);
}

#[test]
fn inactive_decision_audited() {
    let f = Fixture::authorized();
    let (wt, s) = reviewed(&f);
    run(&mut f.engine(&["ready", "revoke"]));
    assert!(
        denied(&mut action(&f, &wt, &s, &["ready", "decide"], "revoked"))
            .contains("inactive_claim")
    );
    let status = run(&mut f.engine(&["ready", "status"]));
    let entry = status["audit"].as_array().unwrap().last().unwrap();
    assert_eq!(entry["number"], 2);
    assert_eq!(entry["attempt"]["request"], "revoked");
    assert_eq!(entry["attempt"]["flow"], s["flow_id"]);
    assert_eq!(entry["attempt"]["revision"], s["revision"].to_string());
    assert_eq!(entry["gate"], "gate_b");
    assert_eq!(entry["result"], "refused");
    assert_eq!(entry["reason"], "inactive_claim");
    for k in ["policy_digest", "artifacts_hash"] {
        assert!(!entry[k].as_str().unwrap().is_empty());
    }
}

#[test]
fn markdown_and_pagination() {
    let f = Fixture::authorized();
    let mut first = vec![];
    for (index, body) in [
        "    ## Acceptance criteria\n    text",
        "####### Acceptance criteria\nsample",
        "~~~md\n## Acceptance criteria\nsample\n~~~",
        "## Acceptance criteria\n    example",
    ]
    .iter()
    .enumerate()
    {
        let n = index as u32 + 1;
        let mut issue = f.issue(n, "maintainer");
        issue["body"] = json!(body);
        f.write(&format!("issue{n}"), issue.clone());
        first.push(issue);
    }
    let mut valid = f.issue(5, "maintainer");
    valid["body"] = json!("## Критерии приёмки\n- Проверить файл");
    f.write("issue5", valid.clone());
    f.write("issues", json!([first, [valid]]));
    assert_eq!(run(&mut f.engine(CLAIM))["number"], 5);
    let trace = fs::read_to_string(f.0.join("trace")).unwrap();
    assert!(trace
        .lines()
        .any(|l| l.contains("issues?") && l.contains("--paginate")));
}

#[test]
fn explicit_rearm() {
    let f = Fixture::authorized();
    let mut issue = f.issue(2, "maintainer");
    f.write("issues", json!([issue]));
    let first = run(&mut f.engine(CLAIM));
    let id = first["claim_id"].as_str().unwrap();
    run(&mut f.engine(&["ready", "block", "--claim", id, "--reason", "ambiguous"]));
    assert_eq!(run(&mut f.engine(CLAIM))["status"], "empty");
    std::thread::sleep(Duration::from_millis(1100));
    let stamp: chrono::DateTime<chrono::Utc> = std::time::SystemTime::now().into();
    let when = stamp.to_rfc3339_opts(chrono::SecondsFormat::Secs, true);
    issue["updated_at"] = json!(when);
    let mut events: Value =
        serde_json::from_slice(&fs::read(f.0.join("events2")).unwrap()).unwrap();
    let rows = events.as_array_mut().unwrap();
    for (id, event, at) in [
        (3, "unlabeled", "2025-01-04T00:00:00Z"),
        (4, "labeled", when.as_str()),
    ] {
        rows.push(json!({"id":id,"event":event,"actor":{"login":"maintainer"},"created_at":at,"label":{"name":"agent-ready"}}));
    }
    f.write("events2", events);
    let mut blocked = issue.clone();
    blocked["labels"]
        .as_array_mut()
        .unwrap()
        .push(json!({"name":"needs-human"}));
    f.write("issue2", blocked);
    assert_eq!(run(&mut f.engine(CLAIM))["status"], "empty");
    f.write("issue2", issue);
    let rearmed = run(&mut f.engine(CLAIM));
    assert_eq!(rearmed["number"], 2);
    assert_ne!(rearmed["claim_id"], id);
}

#[test]
fn ordinary_linked_checkout() {
    let f = Fixture::new();
    let wt = f.0.join("repo/.agents/worktrees/deliver-ready+maintenance");
    f.git(&[
        "worktree",
        "add",
        "-b",
        "deliver-ready/maintenance",
        wt.to_str().unwrap(),
    ]);
    fs::create_dir_all(wt.join(".agents/deliver")).unwrap();
    fs::write(wt.join(".agents/deliver/plan.md"), BODY).unwrap();
    f.write(
        "config.json",
        policy()["templates"]["patch"]["config"].clone(),
    );
    let s = run(f
        .engine(&[
            "init",
            "--host",
            "test",
            "--class",
            "patch",
            "--route",
            "light",
            "--base",
            "main",
            "--forge",
            "github",
            "--config",
            f.0.join("config.json").to_str().unwrap(),
        ])
        .current_dir(&wt));
    assert_eq!(s["step"], "implement");
    assert_eq!(
        run(f.engine(&["next"]).current_dir(&wt))["flow_id"],
        s["flow_id"]
    );
    assert!(!f.0.join(".config/deliver/ready").exists());
}

#[test]
fn host_dispatch_instructions() {
    let guide = include_str!("../../skills/deliver/references/ready.md")
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .to_lowercase();
    for direction in [
        "one fresh deliver context per claimed result",
        "busy wait for a slot",
        "refill after each completion or block",
        "empty with no active claims",
        "independent reviewer",
        "isolation",
        "native binary",
    ] {
        assert!(guide.contains(direction), "{direction}");
    }
}

#[path = "ready/authority.rs"]
mod authority;

#[path = "ready/revocation.rs"]
mod revocation;

#[path = "ready/publication.rs"]
mod publication;

#[path = "ready/concurrency.rs"]
mod concurrency;

#[path = "ready/rolling.rs"]
mod rolling;
