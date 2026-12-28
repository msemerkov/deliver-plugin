use crate::{bounded, common::Sandbox};
use serde_json::{json, Value};
use std::{
    fs,
    os::unix::fs::{symlink, PermissionsExt},
    path::{Path, PathBuf},
};

fn tool(path: &Path, script: &str) {
    fs::write(path, script).unwrap();
    fs::set_permissions(path, fs::Permissions::from_mode(0o700)).unwrap();
}

struct Installation {
    s: Sandbox,
    plugin: PathBuf,
    binary: PathBuf,
    cmd: String,
    config: PathBuf,
    cli: PathBuf,
}
impl Installation {
    fn new() -> Self {
        let s = Sandbox::new();
        let plugin = s.root.join("plugin root");
        let binary = plugin.join("bin/deliver-engine");
        fs::create_dir_all(binary.parent().unwrap()).unwrap();
        fs::copy(env!("CARGO_BIN_EXE_deliver-engine"), &binary).unwrap();
        let home = s.root.join(".codex");
        let install = home.join("skills/deliver");
        for dir in [&install, &plugin.join("skills/deliver")] {
            fs::create_dir_all(dir).unwrap();
            fs::write(dir.join("SKILL.md"), "test").unwrap();
        }
        symlink(binary.parent().unwrap(), install.join("bin")).unwrap();
        let cmd = format!("'{}'", binary.to_str().unwrap().replace('\'', "'\"'\"'"));
        let config = home.join("hooks.json");
        let cli = s.root.join("tools/codex");
        tool(
            &cli,
            r#"#!/bin/sh
set -eu
test "$*" = app-server
for method in initialize hooks/list; do
 IFS= read -r line
 case "$line" in *\"method\":\"$method\"*) ;; *) exit 1 ;; esac
 printf '%s\n' '{"method":"notice","params":{"secret":"private"}}'
 if test "$method" = initialize; then
   printf '%s\n' '{"id":0,"result":{}}'
 elif test "$LIMIT" = 1; then
   printf '%4194305s\n' x
 else
   printf '%s\n' "$RESPONSE"
 fi
done
"#,
        );
        let instance = Self {
            s,
            plugin,
            binary,
            cmd,
            config,
            cli,
        };
        instance.register(None);
        instance
    }
    fn register(&self, extra: Option<&str>) {
        let mut groups = vec![
            json!({"hooks":[{"type":"command","command":format!("{} chat-gate codex",self.cmd)}]}),
        ];
        if let Some(cmd) = extra {
            groups.push(json!({"hooks":[{"type":"command","command":cmd}]}));
        }
        fs::write(
            &self.config,
            json!({"hooks":{"UserPromptSubmit":groups}}).to_string(),
        )
        .unwrap();
    }
    fn response(&self, status: &str) -> String {
        let mut hook = json!({"eventName":"userPromptSubmit","command":format!("{} chat-gate codex",self.cmd),"sourcePath":self.config,"enabled":status!="disabled","trustStatus":"trusted"});
        match status {
            "command" | "sourcePath" | "eventName" => hook[status] = json!("not-matching"),
            "untrusted" | "modified" | "disabled" => hook["trustStatus"] = json!(status),
            _ => (),
        }
        let mut hooks = vec![hook.clone()];
        if status == "duplicate" {
            hooks.push(hook.clone());
        }
        if status == "parallel" {
            hook["command"] = json!("python3 -I /old/hooks/chat-gate.py codex");
            hook["sourcePath"] = json!("/other");
            hooks.push(hook);
        }
        let cwd = if status == "scope" {
            Path::new("/different")
        } else {
            &self.s.main
        };
        json!({"id":1,"result":{"data":[{"cwd":cwd,"hooks":hooks,"errors":[]}]}}).to_string()
    }
    fn doctor(&self, status: &str) -> Value {
        let mut cmd = std::process::Command::new(&self.binary);
        cmd.env_clear()
            .current_dir(&self.s.main)
            .env("HOME", &self.s.root)
            .env("PATH", self.s.root.join("tools"))
            .env("CODEX_HOME", self.config.parent().unwrap())
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .env("GIT_ALLOW_PROTOCOL", "file")
            .args(["doctor", "--native"]);
        if status == "claude" {
            cmd.env("CLAUDE_PLUGIN_ROOT", &self.plugin)
                .env("DELIVER_SESSION_ID", "session");
        } else if !status.is_empty() {
            cmd.env("DELIVER_CODEX_CLI", &self.cli)
                .env("RESPONSE", self.response(status))
                .env("LIMIT", if status == "limit" { "1" } else { "0" });
        }
        let p = bounded::output(&mut cmd, 12);
        assert!(p.status.success() && p.stderr.is_empty(), "{p:?}");
        assert!(!String::from_utf8_lossy(&p.stdout).contains("private"));
        let report: Value = serde_json::from_slice(&p.stdout).unwrap();
        for name in ["python3", "bash", "jq"] {
            assert!(report["checks"].get(name).is_none());
        }
        assert_eq!(report["runtime"], "rust");
        assert_eq!(report["local_tools"], true);
        report
    }
}
#[test]
fn test_codex() {
    let d = Installation::new();
    let before = fs::read(&d.config).unwrap();
    assert_eq!(d.doctor("")["codex_hook"]["status"], "unknown");
    for status in [
        "trusted",
        "untrusted",
        "modified",
        "disabled",
        "command",
        "sourcePath",
        "eventName",
        "scope",
        "duplicate",
        "parallel",
        "limit",
    ] {
        let report = d.doctor(status);
        let expected = match status {
            "trusted" | "untrusted" | "modified" | "disabled" => status,
            _ => "unknown",
        };
        assert_eq!(
            report["codex_hook"]["status"], expected,
            "{status}: {report}"
        );
        assert_eq!(report["client_ready"], status == "trusted");
        assert_eq!(report["publication_ready"], false);
    }
    assert_eq!(fs::read(&d.config).unwrap(), before);
    fs::remove_file(&d.config).unwrap();
    assert_eq!(d.doctor("")["codex_hook"]["status"], "not_registered");
}
#[test]
fn test_mixed_codex_installations() {
    let d = Installation::new();
    for (extra, ready) in [
        ("python3 -I '/old plugin/hooks/chat-gate.py' codex", false),
        ("'old/bin/deliver-engine' chat-gate codex", false),
        ("python3 /unrelated/hook.py", true),
    ] {
        d.register(Some(extra));
        assert_eq!(d.doctor("trusted")["client_ready"], ready);
    }
}
#[test]
fn test_claude() {
    let d = Installation::new();
    let path = d.plugin.join("hooks/hooks.json");
    fs::create_dir(path.parent().unwrap()).unwrap();
    let mut manifest: Value =
        serde_json::from_str(include_str!("../fixtures/client/hooks.json")).unwrap();
    let check = |m: &Value, ready: bool| {
        fs::write(&path, m.to_string()).unwrap();
        assert_eq!(d.doctor("claude")["client_ready"], ready);
    };
    check(&manifest, false);
    for (event, args) in [
        ("UserPromptSubmit", "chat-gate claude"),
        ("PreToolUse", "guard-main-checkout"),
        ("SessionStart", "session-env"),
        ("SubagentStop", "subagent-stop"),
    ] {
        manifest["hooks"][event][0]["hooks"][0]["command"] = json!(format!("{} {args}", d.cmd));
    }
    check(&manifest, true);
    let hook = &manifest["hooks"]["UserPromptSubmit"][0]["hooks"][0];
    for extra in [
        hook.clone(),
        json!({"type":"command","command":"python3 -I /old/hooks/chat-gate.py claude"}),
    ] {
        let mut bad = manifest.clone();
        bad["hooks"]["UserPromptSubmit"][0]["hooks"]
            .as_array_mut()
            .unwrap()
            .push(extra);
        check(&bad, false);
    }
    manifest["hooks"]["PreToolUse"][0]["matcher"] = json!("Edit");
    check(&manifest, false);
}
#[test]
fn test_publication() {
    let d = Installation::new();
    d.s.git(&[
        "remote",
        "set-url",
        "origin",
        "git@github.com:private/test.git",
    ]);
    tool(
        &d.s.root.join("tools/gh"),
        "#!/bin/sh\necho private\ntest \"$*\" = \"auth status\"\n",
    );
    assert_eq!(d.doctor("trusted")["ok"], true);
    d.s.git(&[
        "remote",
        "set-url",
        "--push",
        "origin",
        "git@github.com:other/test.git",
    ]);
    assert_eq!(d.doctor("trusted")["publication_ready"], false);
}
