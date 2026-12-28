use crate::common::Sandbox;
use chrono::{Duration, Utc};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs,
    os::unix::{fs::PermissionsExt, process::CommandExt},
    path::Path,
    process::{Command, Output},
    thread,
    time::Instant,
};

// Use files instead of pipes so a blocked process can neither fill a pipe nor
// keep the parent waiting on EOF. Each sandbox runs one such command at a time.
pub fn bounded(s: &Sandbox, cmd: &mut Command, seconds: u64) -> Output {
    let stdout = s.root.join("cli.stdout");
    let stderr = s.root.join("cli.stderr");
    let mut child = cmd
        .process_group(0)
        .stdout(fs::File::create(&stdout).unwrap())
        .stderr(fs::File::create(&stderr).unwrap())
        .spawn()
        .unwrap();
    let start = Instant::now();
    loop {
        if let Some(status) = child.try_wait().unwrap() {
            return Output {
                status,
                stdout: fs::read(stdout).unwrap(),
                stderr: fs::read(stderr).unwrap(),
            };
        }
        if start.elapsed().as_secs() >= seconds {
            // SAFETY: the unreaped child leads a private process group.
            unsafe {
                libc::killpg(child.id() as libc::pid_t, libc::SIGKILL);
            }
            let _ = child.kill();
            child.wait().unwrap();
            panic!("Deliver timed out after {seconds}s: {:?}", cmd.get_args());
        }
        thread::sleep(std::time::Duration::from_millis(10));
    }
}

pub const FLOW: &str = "11111111111111111111111111111111";
pub const RECEIVER: &str = r#"#!/bin/sh
printf '%s\0' "$@" >> "$HOME/messages"
printf 'private diagnostics\n' >&2
exit 1
"#;
const FORGE: &str = r#"#!/bin/sh
printf '%s\0' "$@" >> "$HOME/requests"
case "$1 $2" in
  'pr view') printf '%s\n' "$VIEW" ;;
  'api graphql') printf '%s\n' "$RULE" ;;
  'api repos/{owner}/{repo}/rules/branches/main?per_page=100') printf '[]\n' ;;
  *) exit 2 ;;
esac
"#;

// The fixture has sorted JSON keys and only strings within the BMP.
pub fn digest(v: &Value) -> String {
    use std::fmt::Write;
    let mut ascii = String::new();
    for c in v.to_string().chars() {
        if c.is_ascii() {
            ascii.push(c)
        } else {
            write!(ascii, "\\u{:04x}", c as u32).unwrap()
        }
    }
    format!("{:x}", Sha256::digest(ascii))
}

pub fn stub(s: &Sandbox, name: &str, body: &str) {
    let path = s.root.join("tools").join(name);
    fs::write(&path, body).unwrap();
    fs::set_permissions(path, fs::Permissions::from_mode(0o700)).unwrap();
}
pub fn trace(s: &Sandbox, name: &str) -> Vec<String> {
    match fs::read_to_string(s.root.join(name)) {
        Ok(log) => log.split_terminator('\0').map(String::from).collect(),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => vec![],
        Err(e) => panic!("{e}"),
    }
}

pub struct Alerts {
    pub s: Sandbox,
    pub state: Value,
    pub expected: Value,
    pub dry_run: bool,
}
impl Alerts {
    pub fn new(results: &str) -> Self {
        let s = Sandbox::new();
        fs::File::create(s.data.join("engine.lock")).unwrap();
        fs::write(s.data.join("plan.md"), "approved").unwrap();
        stub(&s, "gh", FORGE);
        stub(&s, "osascript", RECEIVER);
        let sha = s.git(&["rev-parse", "HEAD"]);
        let repo = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
        let fixture = |data: &str| {
            let mut raw = data.replace("@sha", &sha).replace("@flow", FLOW);
            for (key, path) in [("@main", s.main.as_path()), ("@wt", &s.wt), ("@root", repo)] {
                raw = raw.replace(key, json!(path).to_string().trim_matches('"'));
            }
            serde_json::from_str::<Value>(&raw).unwrap()
        };
        let mut state = fixture(include_str!("../fixtures/alerts/state.json"));
        state["journal"][2]["at"] =
            json!((chrono::DateTime::<Utc>::from(std::time::SystemTime::now())
                - Duration::days(31)
                - Duration::seconds(4))
            .to_rfc3339());
        let expected = fixture(results);
        Self {
            s,
            state,
            expected,
            dry_run: false,
        }
    }
    pub fn command(&self, args: &[&str]) -> Command {
        let mut cmd = self.s.command(args);
        cmd.env_remove("DELIVER_SESSION_ID");
        if self.dry_run {
            cmd.env("DELIVER_NOTIFY_DRY_RUN", "1");
        }
        cmd
    }
    pub fn check_dry_run(&self) {
        if self.dry_run {
            assert!(
                !self.s.root.join("messages").exists(),
                "unexpected desktop notification"
            );
        }
    }
    pub fn save(&self) {
        let mut state = self.state.clone();
        state["checksum"] = json!(digest(&self.state));
        fs::write(self.s.data.join("state.json"), state.to_string()).unwrap();
    }
    pub fn invoke(&self, args: &[&str], status: &str, code: i32) -> Value {
        let sha = if status == "STALE" {
            json!("0".repeat(40))
        } else {
            self.state["pushed_sha"].clone()
        };
        let status = if status == "STALE" { "PENDING" } else { status };
        let view = json!({"headRefOid":sha,"state":"OPEN","statusCheckRollup":[{"context":"lint","state":status}]});
        let rule = json!({"data":{"repository":{"pullRequest":{"headRefOid":sha,"baseRefName":"main","baseRef":{"branchProtectionRule":null}}}}});
        fs::write(self.s.root.join("requests"), "").unwrap();
        let out = bounded(
            &self.s,
            self.command(args)
                .env("VIEW", view.to_string())
                .env("RULE", rule.to_string()),
            40,
        );
        self.check_dry_run();
        assert_eq!(out.status.code(), Some(code), "{args:?}: {out:?}");
        let (data, empty) = if code == 0 {
            (&out.stdout, &out.stderr)
        } else {
            (&out.stderr, &out.stdout)
        };
        assert!(empty.is_empty(), "{out:?}");
        let requests: Vec<Vec<String>> =
            serde_json::from_str(include_str!("../fixtures/alerts/requests.json")).unwrap();
        let n = match status {
            "" => 0,
            "SUCCESS" => 3,
            _ => 1,
        };
        assert_eq!(
            trace(&self.s, "requests"),
            requests[..n].concat(),
            "{out:?}"
        );
        serde_json::from_slice(data).unwrap()
    }
}
