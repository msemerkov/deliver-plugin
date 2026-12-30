//! Inspect the existing installation. No installation changes or credential output.
mod trust;
use crate::{chat, gate, workspace, Result};
use serde_json::{json, Value};
use std::{
    env,
    ffi::CString,
    os::unix::{ffi::OsStrExt, fs::MetadataExt},
    path::{Path, PathBuf},
    process::{Command, Stdio},
    time::{Duration, Instant},
};

fn executable(path: &Path) -> bool {
    let Ok(c) = CString::new(path.as_os_str().as_bytes()) else {
        return false;
    };
    // SAFETY: the C string is NUL terminated and remains live through access.
    path.is_file() && unsafe { libc::access(c.as_ptr(), libc::X_OK) == 0 }
}

pub(crate) fn which(name: &str) -> Option<PathBuf> {
    env::split_paths(&env::var_os("PATH")?)
        .map(|dir| dir.join(name))
        .find(|p| executable(p))
}

// Discard all credential output. Only the issuer CLI exit status is used.
fn authenticated(program: &Path, hostname: &str) -> Option<bool> {
    let mut cmd = Command::new(program);
    cmd.args(["auth", "status", "--hostname", hostname])
        .stdout(Stdio::null())
        .env("GH_PROMPT_DISABLED", "1")
        .env("GIT_TERMINAL_PROMPT", "0");
    let mut child = cmd
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .ok()?;
    let start = Instant::now();
    loop {
        match child.try_wait() {
            Ok(Some(status)) => {
                if !status.success() {
                    return Some(false);
                }
                break;
            }
            Ok(None) if start.elapsed() < Duration::from_secs(12) => {
                std::thread::sleep(Duration::from_millis(10))
            }
            _ => {
                let _ = child.kill();
                let _ = child.wait();
                return None;
            }
        }
    }
    Some(true)
}

fn skill(binary: &Path, source: &Path) -> Value {
    let refresh =
        "Verify CODEX_HOME, the native engine link and SKILL.md in the native installation.";
    let unavailable =
        |reason: &str, hint: &str| json!({"status":"unavailable","reason":reason,"hint":hint});
    let restore = || {
        unavailable(
            "source_unavailable",
            "Restore access to the engine checkout's skills/deliver/SKILL.md.",
        )
    };
    let access = || {
        unavailable(
            "installed_unavailable",
            "Check access to the installed SKILL.md.",
        )
    };
    if !source.is_file() {
        return restore();
    }
    let Some(home) = chat::codex_home() else {
        return access();
    };
    let dir = home.join("skills/deliver");
    let entry = dir.join("SKILL.md");
    let meta = match entry.symlink_metadata() {
        Ok(m) => m,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
            return unavailable("installed_missing", refresh)
        }
        Err(_) => return access(),
    };
    if meta.is_symlink() {
        return unavailable("installed_symlink", refresh);
    }
    if !meta.is_file() {
        return unavailable(
            "installed_unavailable",
            "Expected a regular installed SKILL.md.",
        );
    }
    let (Ok(installed), Ok(engine)) =
        (dir.join("bin/deliver-engine").metadata(), binary.metadata())
    else {
        return unavailable(
            "engine_unavailable",
            "Check the installed engine link and its target.",
        );
    };
    if installed.dev() != engine.dev() || installed.ino() != engine.ino() {
        return unavailable(
            "engine_mismatch",
            "Verify CODEX_HOME and run doctor with the installed engine.",
        );
    }
    let Ok(expected) = workspace::read_regular(source) else {
        return restore();
    };
    let Ok(bytes) = workspace::read_regular(&entry) else {
        return access();
    };
    if bytes != expected {
        return json!({"status":"mismatch","reason":"content_changed","hint":refresh});
    }
    json!({"status":"match","reason":"identical"})
}

fn manifest(root: &Path, exe: &str) -> Option<bool> {
    let raw = workspace::read_regular(&root.join("hooks/hooks.json")).ok()?;
    let data = crate::profile::strict(std::str::from_utf8(&raw).ok()?)?;
    for (event, args) in [
        ("SessionStart", "session-env"),
        ("PreToolUse", "guard-main-checkout"),
        ("UserPromptSubmit", "chat-gate claude"),
        ("SubagentStop", "subagent-stop"),
    ] {
        let expected = format!("{exe} {args}");
        // A plugin-local manifest belongs to this build. A matching entry
        // does not cancel a stale hook in another group for the same event.
        let [group] = data["hooks"][event].as_array()?.as_slice() else {
            return Some(false);
        };
        let [hook] = group["hooks"].as_array()?.as_slice() else {
            return Some(false);
        };
        if (event == "PreToolUse" && group["matcher"] != "Edit|Write|NotebookEdit")
            || hook["type"] != "command"
            || hook["command"] != expected
        {
            return Some(false);
        }
    }
    Some(true)
}

fn same_file(a: &Path, b: &Path) -> bool {
    a.canonicalize()
        .is_ok_and(|p| b.canonicalize().is_ok_and(|q| p == q))
}

fn same_contents(a: &Path, b: &Path) -> bool {
    workspace::read_regular(a).is_ok_and(|x| workspace::read_regular(b).is_ok_and(|y| x == y))
}

// Compare the entire cached plugin, including agent definitions. Never follow
// links inside either tree or treat a non-executable engine as a usable copy.
fn matching_cache(original: &Path, cache: &Path) -> Option<bool> {
    if !executable(&cache.join("bin/deliver-engine")) {
        return Some(false);
    }
    let mut pending = vec![(original.to_owned(), cache.to_owned())];
    while let Some((source, dest)) = pending.pop() {
        let expected = source.symlink_metadata().ok()?;
        let actual = dest.symlink_metadata().ok()?;
        if expected.is_dir() && actual.is_dir() {
            let names = |path: &Path| {
                std::fs::read_dir(path)
                    .ok()?
                    .map(|entry| Some(entry.ok()?.file_name()))
                    .collect::<Option<std::collections::BTreeSet<_>>>()
            };
            let files = names(&source)?;
            if names(&dest)? != files {
                return Some(false);
            }
            pending.extend(
                files
                    .into_iter()
                    .map(|name| (source.join(&name), dest.join(name))),
            );
        } else if !expected.is_file()
            || !actual.is_file()
            || expected.len() != actual.len()
            || !same_contents(&source, &dest)
        {
            return Some(false);
        }
    }
    Some(true)
}

// The registered Claude plugin is copied into the client cache. Its hook
// commands stay bound to the installed release, including after rollback.
fn claude_manifest(root: &Path, command: &str) -> Option<bool> {
    let host = PathBuf::from(env::var_os("CLAUDE_PLUGIN_ROOT")?)
        .canonicalize()
        .ok()?;
    if root == host && manifest(root, command) == Some(true) {
        return Some(true);
    }
    let raw = workspace::read_regular(&host.join("hooks/hooks.json")).ok()?;
    let data = crate::profile::strict(std::str::from_utf8(&raw).ok()?)?;
    let cmd = data["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        .as_str()?
        .strip_suffix(" session-env")?;
    // Accept only quote()'s exact output. No shell expansion or execution.
    let path = cmd
        .strip_prefix('\'')
        .and_then(|s| s.strip_suffix('\''))
        .unwrap_or(cmd)
        .replace("'\"'\"'", "'");
    let binary = Path::new(&path);
    if !binary.is_absolute()
        || !binary.ends_with("plugin/bin/deliver-engine")
        || crate::analysis::quote(&path) != cmd
        || binary.canonicalize().ok()? != binary
    {
        return Some(false);
    }
    let original = binary.parent()?.parent()?;
    let release = original.parent()?;
    if !release.parent()?.ends_with("releases")
        || !release.join("signed.bundle").is_file()
        || (root != original && root != host)
        || !executable(binary)
        || manifest(original, cmd) != Some(true)
    {
        return Some(false);
    }
    matching_cache(original, &host)
}

fn launch_host() -> &'static str {
    let launch = PathBuf::from(env::args_os().next().unwrap_or_default());
    if launch.ends_with(".kimi-code/skills/deliver/bin/deliver-engine") {
        "kimi-code"
    } else if launch.ends_with(".gemini/config/plugins/deliver/bin/deliver-engine") {
        "antigravity"
    } else if env::var_os("CLAUDE_PLUGIN_ROOT").is_some_and(|s| !s.is_empty()) {
        "claude"
    } else if env::var_os("KIMI_CODE_SESSION_ID").is_some_and(|s| !s.is_empty()) {
        "kimi-code"
    } else {
        "codex"
    }
}

fn adapter_checks(host: &str, root: &Path, binary: &Path, checks: &mut Value) -> Option<()> {
    let home = env::home_dir()?;
    let release = root.parent()?;
    if host == "kimi-code" {
        let config = home.join(".kimi-code");
        let dir = config.join("skills/deliver");
        checks["kimi_install"] = json!(
            same_file(&dir.join("bin/deliver-engine"), binary)
                && same_contents(&dir.join("SKILL.md"), &root.join("skills/deliver/SKILL.md"))
        );
        let cmd = format!(
            "{} guard-main-checkout kimi || exit 2",
            crate::analysis::quote(binary.to_str()?)
        );
        let guard = workspace::read_regular(&release.join("kimi/guard.json")).ok()?;
        let text = workspace::read_regular(&config.join("config.toml")).ok()?;
        let text = std::str::from_utf8(&text).ok()?;
        let line = format!("hooks = [{{event=\"PreToolUse\", matcher=\"^(Write|Edit)$\", command={}, timeout=10}}]\n", json!(cmd));
        checks["kimi_guard"] = json!(
            serde_json::from_slice::<String>(&guard).ok()? == cmd
                && text
                    .strip_prefix("# Managed by deliver-update\n")
                    .unwrap_or(text)
                    .starts_with(&line)
        );
    } else {
        let dir = home.join(".gemini/config/plugins/deliver");
        checks["antigravity_install"] = json!(
            same_file(&dir.join("bin/deliver-engine"), binary)
                && same_file(
                    &dir.join("skills/deliver/SKILL.md"),
                    &root.join("skills/deliver/SKILL.md")
                )
                && ["plugin.json", "agents"]
                    .iter()
                    .all(|p| same_file(&dir.join(p), &release.join("antigravity").join(p)))
        );
    }
    Some(())
}

// Only probe public forges when the host is unambiguous. Never infer it
// from a path, query, password or another part of a remote URL.
fn public_forge(remote: &str) -> Option<(&'static str, &'static str)> {
    if remote.chars().any(|c| c.is_control() || c.is_whitespace()) {
        return None;
    }
    fn git_user(host: &str) -> &str {
        host.strip_prefix("git@").unwrap_or(host)
    }
    let host = if let Some((scheme, rest)) = remote.split_once("://") {
        let (authority, path) = rest.split_once('/')?;
        if path.is_empty() {
            return None;
        }
        let authority = match scheme.to_ascii_lowercase().as_str() {
            "ssh" => git_user(authority),
            "https" | "http" | "git" => authority,
            _ => return None,
        };
        if let Some((host, port)) = authority.split_once(':') {
            if !port.bytes().all(|c| c.is_ascii_digit()) || port.parse::<u16>().ok()? == 0 {
                return None;
            }
            host
        } else {
            authority
        }
    } else {
        // Git's scp-style syntax: [git@]hostname:repository.
        let (authority, path) = remote.split_once(':')?;
        if path.is_empty() || path.contains('@') {
            return None;
        }
        git_user(authority)
    };
    match host.to_ascii_lowercase().as_str() {
        "github.com" => Some(("gh", "github.com")),
        "gitlab.com" => Some(("glab", "gitlab.com")),
        _ => None,
    }
}

pub fn doctor(root: &Path, requested: Option<&str>) -> Result<Value> {
    let binary = crate::engine_path().map_err(|_| "missing engine")?;
    let cmd = crate::analysis::quote(binary.to_str().ok_or("invalid engine path")?);
    let mut checks = json!({"git":which("git").is_some(),"engine":executable(&binary)});
    let source = root.join("skills/deliver/SKILL.md");
    checks["skill"] = json!(source.is_file());
    let mut report = json!({});
    report["runtime"] = json!("rust");
    report["local_tools"] = json!(checks["git"] == true && checks["engine"] == true);
    let present = |name| env::var_os(name).is_some_and(|v| !v.is_empty());
    let host = requested.unwrap_or_else(|| launch_host());
    report["host"] = json!(host);
    report["model_login"] = json!({"status":"unknown","source":"unknown"});
    report["project_tools"] = project_tools();
    if host == "kimi-code" || host == "antigravity" {
        if adapter_checks(host, root, &binary, &mut checks).is_none() {
            checks["registration"] = json!(false);
        }
    } else if host == "claude" {
        checks["claude_session"] = json!(present("DELIVER_SESSION_ID"));
        checks["claude_hooks_manifest"] = json!(claude_manifest(root, &cmd) == Some(true));
    } else {
        if host != "codex" {
            return Err("invalid_host".into());
        }
        (report["codex_hook"], report["model_login"]) =
            trust::diagnose(&chat::codex_command(&binary).ok_or("invalid hook path")?);
        checks["codex_hook_registered"] = json!(report["codex_hook"]["status"] != "not_registered");
        checks["codex_hook_trusted"] = json!(report["codex_hook"]["status"] == "trusted");
        report["codex_skill"] = skill(&binary, &source);
        if report["codex_skill"]["status"] != "match" {
            report["codex_skill"]["hint"]=json!("Verify CODEX_HOME, the native engine link and SKILL.md in the native installation.");
        }
        checks["codex_install"] = json!(report["codex_skill"]["status"] == "match");
    }
    let optional = report["codex_hook"]["reason"] == "not_registered";
    let ready = |checks: &Value| {
        checks.as_object().unwrap().iter().all(|(k, v)| {
            v == true
                || optional && matches!(k.as_str(), "codex_hook_registered" | "codex_hook_trusted")
        })
    };
    report["client_ready"] = json!(ready(&checks));
    let remote = gate::git(&["remote", "get-url", "origin"])
        .and_then(|url| {
            let push = gate::git(&["remote", "get-url", "--push", "--all", "origin"])?;
            checks["push_matches_origin"] = json!(url == push);
            Ok(url)
        })
        .unwrap_or_default();
    checks["origin"] = json!(!remote.is_empty());
    let forge = public_forge(&remote);
    let tool = forge.map(|(name, _)| name);
    let forge_status = if let Some((name, hostname)) = forge {
        let path = which(name);
        checks[name] = json!(path.is_some());
        let auth = path
            .as_deref()
            .and_then(|path| authenticated(path, hostname));
        checks["authenticated"] = json!(auth.unwrap_or(false));
        match (path, auth) {
            (None, _) => "cli_missing",
            (_, Some(true)) => "authenticated",
            (_, Some(false)) => "auth_failed",
            _ => "unknown",
        }
    } else {
        "unknown"
    };
    report["forge_access"] = json!({"status":forge_status,"cli":tool,"write_access":"unknown"});
    report["publication_ready"] = json!(
        report["local_tools"] == true
            && checks["push_matches_origin"] == true
            && checks["authenticated"] == true
    );
    report["ok"] = json!(tool.is_some() && ready(&checks));
    report["checks"] = checks;
    report["forge_cli"] = json!(tool);
    report["authentication"] = json!(if tool.is_some() {
        "cli_status"
    } else {
        "unknown_forge"
    });
    Ok(report)
}

// Report availability by check ID only. Never run a command from a project,
// print its arguments or infer tooling from incidental repository files.
fn project_tools() -> Value {
    let Ok(entries) = crate::profile::load().and_then(|profile| gate::entries(&profile)) else {
        return json!({"status":"unknown","reason":"invalid_profile"});
    };
    if entries.is_empty() {
        return json!({"status":"unknown","reason":"no_project_checks"});
    }
    let mut checks = json!({});
    let mut available = true;
    for row in entries {
        let (Some(id), Some(program)) = (row["id"].as_str(), row["argv"][0].as_str()) else {
            return json!({"status":"unknown","reason":"invalid_profile"});
        };
        let found = if program.contains('/') {
            executable(Path::new(program))
        } else {
            which(program).is_some()
        };
        checks[id] = json!(found);
        available &= found;
    }
    json!({"status":if available{"available"}else{"missing"},"source":".deliver.yaml","checks":checks})
}
