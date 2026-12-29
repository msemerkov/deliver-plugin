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
 printf '%s\n' '{"method":"notice","params":{"secret":"__private_132__"}}'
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
            .env("TMPDIR", &self.s.root)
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
        assert!(!String::from_utf8_lossy(&p.stdout).contains("__private_132__"));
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
        ("/old/bin/deliver-engine chat-gate codex --stale", false),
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
fn foreign_or_ambiguous_origins_never_probe_credentials() {
    let d = Installation::new();
    let marker = d.s.root.join("probed");
    for cli in ["gh", "glab"] {
        tool(
            &d.s.root.join("tools").join(cli),
            "#!/bin/sh\necho ran > \"$HOME/probed\"\n",
        );
    }
    for remote in [
        "https://git.example.org/team@github.com/repo",
        "https://github.com:pass@example.org/org/repo",
        "https://user@github.com/org/repo",
        "ssh://git@gitlab.com:pass@example.org/org/repo",
        "/local/git@github.com:owner/name.git",
        "https://github.com.example.org/user/repo",
        "https://example.net/?redirect=https://gitlab.com/group/name",
        "https://github.com:99999/org/repo",
        "file://github.com/org/repo",
    ] {
        d.s.git(&["remote", "set-url", "origin", remote]);
        let report = d.doctor("");
        assert!(!marker.exists(), "{remote}");
        assert_eq!(report["forge_access"]["status"], "unknown", "{remote}");
        assert!(report["forge_cli"].is_null(), "{remote}");
        assert_eq!(report["publication_ready"], false, "{remote}");
    }
    for remote in [
        "https://GitHub.com/owner/name",
        "ssh://git@gitlab.com:22/team/name.git",
        "git@github.com:owner/name.git",
    ] {
        d.s.git(&["remote", "set-url", "origin", remote]);
        assert_eq!(
            d.doctor("")["forge_access"]["status"],
            "authenticated",
            "{remote}"
        );
        fs::remove_file(&marker).unwrap();
    }
}

#[test]
fn test_publication() {
    let d = Installation::new();
    d.s.git(&[
        "remote",
        "set-url",
        "origin",
        "git@github.com:__private_132__/test.git",
    ]);
    tool(
        &d.s.root.join("tools/gh"),
        "#!/bin/sh\necho __private_132__\ntest \"$*\" = \"auth status --hostname github.com\"\n",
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

#[test]
fn codex_restart_reads_fresh_status_and_no_account_data_leaks() {
    let d = Installation::new();
    let before = fs::read(&d.config).unwrap();
    let state = d.s.root.join("state");
    let line = r#"#!/bin/sh
set -eu
test "$*" = app-server
printf '%s\n' "$$" >> "$HOME/starts"
for method in initialize hooks/list account/read; do
 IFS= read -r line
 case "$line" in *\"method\":\"$method\"*) ;; *) exit 1 ;; esac
 case "$method" in
 initialize) printf '%s\n' '{"id":0,"result":{}}';;
 hooks/list) IFS= read -r reply < "$HOME/state"
             printf '%s\n' "$reply";;
 account/read) case "$line" in *'"refreshToken":false'*) ;; *) exit 1 ;; esac
 printf '%s\n' '{"id":2,"result":{"account":{"type":"chatgpt","email":"__private_132__"},"requiresOpenaiAuth":true}}';;
 esac
done
"#;
    tool(&d.cli, line);
    for status in ["untrusted", "trusted", "modified", "disabled"] {
        fs::write(&state, format!("{}\n", d.response(status))).unwrap();
        let report = d.doctor("probe");
        assert_eq!(report["codex_hook"]["status"], status);
        assert_eq!(report["codex_hook"]["cli"], "configured");
        assert_eq!(report["codex_hook"]["event"], "UserPromptSubmit");
        assert_eq!(report["codex_hook"]["source"], json!(d.config));
        assert_eq!(
            report["codex_hook"]["expected_command"],
            format!("{} chat-gate codex", d.cmd)
        );
        assert_eq!(report["client_ready"], status == "trusted");
        assert_eq!(report["model_login"]["status"], "signed_in");
        assert_eq!(fs::read(&d.config).unwrap(), before);
        assert_eq!(
            fs::read_to_string(&state).unwrap(),
            format!("{}\n", d.response(status))
        );
    }
    assert_eq!(
        fs::read_to_string(d.s.root.join("starts"))
            .unwrap()
            .lines()
            .count(),
        4
    );
}

#[test]
fn codex_hook_diagnostic_reasons_are_actionable() {
    let d = Installation::new();
    let unconfigured = d.doctor("");
    assert_eq!(unconfigured["codex_hook"]["reason"], "cli_unconfigured");
    assert_eq!(unconfigured["model_login"]["status"], "unknown");
    assert_eq!(d.doctor("disabled")["codex_hook"]["reason"], "disabled");
    assert_eq!(d.doctor("modified")["codex_hook"]["reason"], "modified");
    assert_eq!(
        d.doctor("command")["codex_hook"]["reason"],
        "command_mismatch"
    );
    fs::remove_file(&d.cli).unwrap();
    assert_eq!(d.doctor("")["codex_hook"]["reason"], "cli_missing");
    assert_eq!(d.doctor("trusted")["codex_hook"]["reason"], "cli_missing");
    fs::write(&d.config,json!({"hooks":{"UserPromptSubmit":[{"hooks":[{"type":"command","command":"/__private_132__/old/deliver-engine chat-gate codex"}]}]}}).to_string()).unwrap();
    let changed = d.doctor("trusted");
    assert_eq!(changed["codex_hook"]["reason"], "command_mismatch");
    assert_eq!(changed["client_ready"], false);
    fs::write(&d.config, "{").unwrap();
    assert_eq!(d.doctor("")["codex_hook"]["reason"], "invalid_registration");
    fs::remove_file(&d.config).unwrap();
    let optional = d.doctor("");
    assert_eq!(optional["codex_hook"]["reason"], "not_registered");
    assert_eq!(optional["client_ready"], true);
}

#[test]
fn malformed_delivery_hook_is_not_terminal_only() {
    let d = Installation::new();
    for suffix in [
        "chat-gate",
        "chat-gate claude",
        "chat-gate codex --stale",
        "'chat-gate' bad",
    ] {
        let hook = json!({"type":"command","command":format!("{} {suffix}",d.cmd)});
        fs::write(
            &d.config,
            json!({"hooks":{"UserPromptSubmit":[{"hooks":[hook]}]}}).to_string(),
        )
        .unwrap();
        let report = d.doctor("");
        assert_eq!(
            report["codex_hook"]["reason"], "command_mismatch",
            "{suffix}"
        );
        assert_eq!(report["client_ready"], false);
    }
    for unrelated in ["doctor", "chat-gatekeeper codex"] {
        let hook = json!({"type":"command","command":format!("{} {unrelated}",d.cmd)});
        fs::write(
            &d.config,
            json!({"hooks":{"UserPromptSubmit":[{"hooks":[hook]}]}}).to_string(),
        )
        .unwrap();
        assert_eq!(d.doctor("")["codex_hook"]["reason"], "not_registered");
    }
}

#[test]
fn model_login_forge_and_project_tools_are_independent() {
    let d = Installation::new();
    let clean = d.doctor("trusted");
    for key in ["project_tools", "model_login", "forge_access"] {
        assert_eq!(clean[key]["status"], "unknown");
    }
    let project = d.s.main.join(".deliver.yaml");
    fs::write(&project,r#"{"test":["never-run","__private_132__"],"build":["missing"],"local_checks":[{"id":"lint","argv":["./lint"],"required":false}]}"#).unwrap();
    tool(
        &d.s.root.join("tools/never-run"),
        "#!/bin/sh\necho ran > \"$HOME/ran\"\n",
    );
    tool(
        &d.s.main.join("lint"),
        "#!/bin/sh\necho ran > \"$HOME/ran\"\n",
    );
    d.s.git(&[
        "remote",
        "set-url",
        "origin",
        "git@gitlab.com:__private_132__/test.git",
    ]);
    let cli = d.s.root.join("tools/glab");
    assert_eq!(d.doctor("trusted")["forge_access"]["status"], "cli_missing");
    tool(&cli, "#!/bin/sh\necho __private_132__\nexit 1\n");
    let report = d.doctor("trusted");
    assert_eq!(report["client_ready"], true);
    assert_eq!(report["model_login"]["status"], "unknown");
    assert_eq!(report["forge_access"]["status"], "auth_failed");
    assert_eq!(report["project_tools"]["status"], "missing");
    assert_eq!(report["project_tools"]["checks"]["test"], true);
    assert_eq!(report["project_tools"]["checks"]["lint"], true);
    assert_eq!(report["project_tools"]["checks"]["build"], false);
    tool(
        &cli,
        "#!/bin/sh\ntest \"$*\" = \"auth status --hostname gitlab.com\"\n",
    );
    let ready = d.doctor("trusted");
    assert_eq!(ready["forge_access"]["status"], "authenticated");
    assert_eq!(ready["forge_access"]["write_access"], "unknown");
    assert_eq!(ready["publication_ready"], true);
    assert_eq!(ready["project_tools"]["status"], "missing");
    fs::write(&project, r#"{"test":["never-run","__private_132__"]}"#).unwrap();
    assert_eq!(d.doctor("trusted")["project_tools"]["status"], "available");
    fs::write(&project, "{").unwrap();
    assert_eq!(d.doctor("trusted")["project_tools"]["status"], "unknown");
    assert!(!d.s.root.join("ran").exists());
    assert_eq!(d.doctor("claude")["model_login"]["status"], "unknown");
}

#[test]
fn explicit_codex_account_probe_can_report_signed_out_without_hook() {
    let d = Installation::new();
    fs::remove_file(&d.config).unwrap();
    tool(
        &d.cli,
        r#"#!/bin/sh
set -eu
test "$*" = app-server
IFS= read -r line
printf '%s\n' '{"id":0,"result":{}}'
IFS= read -r line
case "$line" in *'"method":"account/read"'*'"refreshToken":false'*) ;; *) exit 1 ;; esac
printf '%s\n' '{"id":2,"result":{"account":null,"requiresOpenaiAuth":true}}'
"#,
    );
    let r = d.doctor("probe");
    assert_eq!(
        r["model_login"],
        json!({"status":"signed_out","source":"codex_account"})
    );
    assert_eq!(r["client_ready"], true);
    assert_eq!(r["codex_hook"]["status"], "not_registered");
    assert!(!d.config.exists());
}
