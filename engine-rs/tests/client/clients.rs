use crate::{bounded, common::Sandbox};
use serde_json::{json, Value};
use std::{
    fs,
    os::unix::fs::symlink,
    path::{Path, PathBuf},
    time::{Duration, SystemTime},
};

struct Case {
    s: Sandbox,
    progress: PathBuf,
    doc: Value,
    event: Value,
}
impl Case {
    fn new() -> Self {
        let s = Sandbox::new();
        let progress = s.data.join("progress.json");
        let doc = json!({"session_id":"test","child_session_ids":["child"],"flow":"deliver demo","steps":["start","your review","finish"],"current":2,"note":"проверка"});
        let event = json!({"session_id":"test","cwd":s.main,"tool_name":"Write","tool_input":{"file_path":"product"}});
        let c = Self {
            s,
            progress,
            doc,
            event,
        };
        c.save();
        c
    }
    fn save(&self) {
        fs::write(&self.progress, self.doc.to_string()).unwrap();
    }
    fn call(&self, args: &[&str], data: &Value, env: &[(&str, &str)], code: i32) -> String {
        let file = self.s.root.join("input");
        fs::write(
            &file,
            data.as_str()
                .map(str::to_owned)
                .unwrap_or_else(|| data.to_string()),
        )
        .unwrap();
        let p = bounded::output(
            self.s
                .command(args)
                .current_dir(&self.s.main)
                .env_remove("DELIVER_SESSION_ID")
                .envs(env.iter().copied())
                .stdin(fs::File::open(file).unwrap()),
            12,
        );
        assert_eq!(p.status.code(), Some(code), "{args:?} {p:?}");
        if code == 0 || args[0] == "check-main-checkout" {
            assert!(p.stderr.is_empty(), "{p:?}");
        }
        assert_eq!(
            fs::read(self.s.main.join("product")).unwrap(),
            b"unsaved user edits"
        );
        String::from_utf8(p.stdout).unwrap()
    }
    fn guard(&self, code: i32) -> String {
        self.call(&["guard-main-checkout"], &self.event, &[], code)
    }
    fn assert_denied(&self, hook: &str, name: &str) -> String {
        let reason=format!("Blocked by deliver worktree guard: active flow for this session is isolated in worktree {}. Write to {} instead of main checkout {}.",self.s.wt.display(),self.s.wt.join(name).display(),self.s.main.display());
        assert_eq!(
            serde_json::from_str::<Value>(hook).unwrap(),
            json!({"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":reason}})
        );
        reason
    }
    fn status(&self, data: &Value) -> String {
        self.call(&["statusline"], data, &[], 0)
    }
}
#[test]
fn test_guard() {
    let c = Case::new();
    for sid in ["test", "child", "other"] {
        for name in [
            "product",
            "new dir/a.ipynb",
            c.s.wt.join("product").to_str().unwrap(),
            ".git/index",
            ".agents/worktrees/other/x",
            ".claude/worktrees/b/x",
        ] {
            let deny = sid != "other" && matches!(name, "product" | "new dir/a.ipynb");
            let mut event = c.event.clone();
            event["session_id"] = json!(sid);
            event["tool_input"] = json!({"notebook_path":name});
            let hook = c.call(&["guard-main-checkout"], &event, &[], 0);
            let cli = c.call(
                &["check-main-checkout", name, sid, c.s.main.to_str().unwrap()],
                &Value::Null,
                &[],
                if deny { 2 } else { 0 },
            );
            if deny {
                let reason = c.assert_denied(&hook, name);
                assert_eq!(cli, format!("{reason}\n"));
            } else {
                assert_eq!((hook, cli), (String::new(), String::new()));
            }
        }
    }
    c.s.assert_main_intact();
}
#[test]
fn test_session() {
    let c = Case::new();
    let path = c.s.root.join("env file");
    let env = [("CLAUDE_ENV_FILE", path.to_str().unwrap())];
    for sid in ["abc.A_1-2", "not safe", "$(echo bad)", "", "привет"] {
        fs::write(&path, "before\n").unwrap();
        assert_eq!(
            c.call(&["session-env"], &json!({"session_id":sid}), &env, 0),
            ""
        );
        assert_eq!(
            fs::read_to_string(&path).unwrap(),
            if sid == "abc.A_1-2" {
                "before\nexport DELIVER_SESSION_ID=abc.A_1-2\n"
            } else {
                "before\n"
            }
        );
    }
    fs::remove_file(&path).unwrap();
    symlink(c.s.main.join("product"), &path).unwrap();
    c.call(&["session-env"], &c.event, &env, 2);
    c.s.assert_main_intact();
}
#[test]
fn test_status() {
    let mut c = Case::new();
    let expected: Value =
        serde_json::from_str(include_str!("../fixtures/client/status.json")).unwrap();
    for current in 0..4 {
        c.doc["current"] = json!(current);
        c.save();
        for (i, cwd) in [&c.s.wt, &c.s.main, &c.s.root].into_iter().enumerate() {
            let data = json!({"workspace":{"current_dir":cwd},"model":{"display_name":"Model"}});
            assert_eq!(
                c.status(&data),
                expected[current][i]
                    .as_str()
                    .unwrap()
                    .replace("$ROOT", c.s.root.file_name().unwrap().to_str().unwrap())
            );
        }
    }
    assert_eq!(c.status(&json!("not json")), expected[4]);
}
#[test]
fn test_outside_repository() {
    let c = Case::new();
    assert_eq!(
        c.call(
            &[
                "check-main-checkout",
                c.s.root.join("other/new").to_str().unwrap(),
                "test"
            ],
            &Value::Null,
            &[],
            0
        ),
        ""
    );
}
fn age(path: &Path, seconds: u64) {
    fs::File::open(path)
        .unwrap()
        .set_modified(SystemTime::now() - Duration::from_secs(seconds))
        .unwrap();
}
// Exact event-based status lines from the 2.8 adapter (no model field).
const MAIN: &str = "\x1b[36mmain\x1b[0m\x1b[2m · \x1b[0m\x1b[32mmain\x1b[0m\n";
const OTHER:&str="\x1b[33m⏸ deliver demo\x1b[0m ●◉○ \x1b[33m[2/3] your review — ждёт тебя\x1b[0m\x1b[2m · \x1b[0m\x1b[2mпроверка\x1b[0m\x1b[2m (worktree)\x1b[0m\n";
const LOCAL:&str="\x1b[33m⏸ local\x1b[0m ●◉○ \x1b[33m[2/3] your review — ждёт тебя\x1b[0m\x1b[2m · \x1b[0m\x1b[2mпроверка\x1b[0m\n";

#[test]
fn test_inactive() {
    let mut c = Case::new();
    for state in ["old", "done", "other"] {
        c.doc["done"] = json!(state == "done");
        c.doc["session_id"] = json!(if state == "other" { "x" } else { "test" });
        c.save();
        if state == "old" {
            age(&c.progress, 86400 * 365);
        }
        assert_eq!(c.guard(0), "");
        let second = if state == "other" { OTHER } else { "" };
        assert_eq!(c.status(&c.event), format!("{MAIN}{second}"));
    }
}
#[test]
fn test_selection() {
    let c = Case::new();
    let local = c.s.main.join(".agents/deliver/progress.json");
    fs::create_dir_all(local.parent().unwrap()).unwrap();
    let mut doc = c.doc.clone();
    doc["flow"] = json!("local");
    fs::write(&local, doc.to_string()).unwrap();
    age(&local, 120);
    assert_eq!(c.status(&c.event), format!("{MAIN}{LOCAL}"));
    c.assert_denied(&c.guard(0), "product");
    age(&c.progress, 180);
    assert_eq!(c.guard(0), "");
    assert_eq!(
        c.call(
            &["statusline"],
            &c.event,
            &[("DELIVER_FLOW_MAX_AGE_SECONDS", "60")],
            0
        ),
        MAIN
    );
}
#[test]
fn test_linked_target() {
    let c = Case::new();
    symlink(&c.s.main, c.s.wt.join("alias")).unwrap();
    symlink(c.s.main.join("product"), c.s.wt.join("file")).unwrap();
    symlink(c.s.wt.join("product"), c.s.main.join("outgoing")).unwrap();
    for path in [
        c.s.main.join("outgoing"),
        c.s.wt.join("file"),
        c.s.wt.join("alias/missing/file"),
        c.s.main.join(".agents/worktrees/../../file"),
    ] {
        let mut event = c.event.clone();
        event["tool_input"]["file_path"] = json!(path);
        let answer: Value =
            serde_json::from_str(&c.call(&["pre-tool-use"], &event, &[], 0)).unwrap();
        assert_eq!(answer["hookSpecificOutput"]["permissionDecision"], "deny");
    }
}
#[test]
fn test_fail_closed() {
    let c = Case::new();
    let mut blank = c.event.clone();
    blank["session_id"] = json!("");
    for data in [json!("broken"), json!({}), blank] {
        c.call(&["pre-tool-use"], &data, &[], 2);
    }
    let git = c.s.root.join("tools/git");
    let target = fs::read_link(&git).unwrap();
    fs::remove_file(&git).unwrap();
    c.guard(2);
    symlink(target, &git).unwrap();
    fs::write(&c.progress, "{").unwrap();
    c.guard(2);
    assert_eq!(c.status(&c.event).lines().count(), 1);
    fs::remove_file(&c.progress).unwrap();
    symlink(c.s.main.join("product"), &c.progress).unwrap();
    c.guard(2);
}
#[test]
fn test_status_escapes() {
    let mut c = Case::new();
    c.doc["note"] = json!("hello\x1b[2J\nsecret");
    c.save();
    c.event["model"] = json!({"display_name":"bad\x1b[2J"});
    let status = c.status(&c.event);
    assert!(!status.contains("\x1b[2J"));
    assert_eq!(status.lines().count(), 2);
}
