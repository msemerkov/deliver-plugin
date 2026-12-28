//! Inspect the existing installation. No installation changes or credential output.
mod trust;
use crate::{chat, gate, workspace, Result};
use serde_json::{json, Value};
use std::{
    env,
    ffi::CString,
    io::Read,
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

// Probe the legacy runtime only for doctor. All other readers work without it.
fn probe(program: &Path, python: bool) -> Option<bool> {
    let mut cmd = Command::new(program);
    if python {
        cmd.args(["-I", "-S", "--version"]).stdout(Stdio::piped());
    } else {
        cmd.args(["auth", "status"])
            .stdout(Stdio::null())
            .env("GH_PROMPT_DISABLED", "1")
            .env("GIT_TERMINAL_PROMPT", "0");
    }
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
    if !python {
        return Some(true);
    }
    let mut text = String::new();
    child.stdout?.take(128).read_to_string(&mut text).ok()?;
    let mut version = text.strip_prefix("Python ")?.trim().split('.');
    Some(
        (
            version.next()?.parse::<u32>().ok()?,
            version.next()?.parse::<u32>().ok()?,
        ) >= (3, 9),
    )
}

fn skill(binary: &Path, source: &Path) -> Value {
    #[cfg(not(feature = "legacy-compat"))]
    let refresh =
        "Verify CODEX_HOME, the native engine link and SKILL.md in the native installation.";
    #[cfg(feature="legacy-compat")]
    let refresh="Save any local edits first. From the trusted plugin checkout with the same CODEX_HOME, run bash scripts/install.sh --target codex, then restart the session.";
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

pub fn doctor(root: &Path, native: bool, requested: Option<&str>) -> Result<Value> {
    let binary = if native {
        crate::engine_path().map_err(|_| "missing engine")?
    } else {
        root.join("bin/deliver-engine")
    };
    let cmd = crate::analysis::quote(binary.to_str().ok_or("invalid engine path")?);
    let mut checks = json!({"git":which("git").is_some(),"engine":executable(&binary)});
    #[cfg(feature = "legacy-compat")]
    if !native {
        for tool in ["bash", "jq", "python3"] {
            checks[tool] = json!(which(tool).is_some());
        }
        checks["python_version"] = json!(which("python3")
            .and_then(|path| probe(&path, true))
            .unwrap_or(false));
        checks["chat_hook"] = json!(root.join("hooks/chat-gate.py").is_file());
    }
    let source = root.join("skills/deliver/SKILL.md");
    checks["skill"] = json!(source.is_file());
    let mut report = json!({});
    if native {
        report["runtime"] = json!("rust");
        report["local_tools"] = json!(checks["git"] == true && checks["engine"] == true);
    }
    let present = |name| env::var_os(name).is_some_and(|v| !v.is_empty());
    let host = requested.unwrap_or_else(|| {
        if native {
            launch_host()
        } else if present("CLAUDE_PLUGIN_ROOT") {
            "claude"
        } else {
            "codex"
        }
    });
    if native {
        report["host"] = json!(host);
    }
    if host == "kimi-code" || host == "antigravity" {
        if adapter_checks(host, root, &binary, &mut checks).is_none() {
            checks["registration"] = json!(false);
        }
    } else if host == "claude" {
        checks["claude_session"] = json!(present("DELIVER_SESSION_ID"));
        checks["claude_hooks_manifest"] = json!(if native {
            claude_manifest(root, &cmd) == Some(true)
        } else {
            root.join("hooks/hooks.json").is_file()
        });
    } else {
        if host != "codex" {
            return Err("invalid_host".into());
        }
        if native {
            report["codex_hook"] = trust::diagnose(&format!("{cmd} chat-gate codex"));
            checks["codex_hook_registered"] =
                json!(report["codex_hook"]["status"] != "not_registered");
            checks["codex_hook_trusted"] = json!(report["codex_hook"]["status"] == "trusted");
        } else {
            checks["codex_hook_registered"] = json!(chat::registered(root) == Some(true));
        }
        report["codex_skill"] = skill(&binary, &source);
        if native && report["codex_skill"]["status"] != "match" {
            report["codex_skill"]["hint"]=json!("Verify CODEX_HOME, the native engine link and SKILL.md in the native installation.");
        }
        checks["codex_install"] = json!(report["codex_skill"]["status"] == "match");
    }
    let optional =
        native && report["codex_hook"]["status"] == "not_registered" && trust::no_delivery_hook();
    let ready = |checks: &Value| {
        checks.as_object().unwrap().iter().all(|(k, v)| {
            v == true
                || optional && matches!(k.as_str(), "codex_hook_registered" | "codex_hook_trusted")
        })
    };
    if native {
        report["client_ready"] = json!(ready(&checks));
    }
    let remote = gate::git(&["remote", "get-url", "origin"])
        .and_then(|url| {
            let push = gate::git(&["remote", "get-url", "--push", "--all", "origin"])?;
            checks["push_matches_origin"] = json!(url == push);
            Ok(url)
        })
        .unwrap_or_default();
    checks["origin"] = json!(!remote.is_empty());
    let host = regex::Regex::new(r"(?:^|://|@)(github|gitlab)\.com[:/]").unwrap();
    let tool =
        host.captures(&remote.to_lowercase())
            .map(|m| if &m[1] == "github" { "gh" } else { "glab" });
    if let Some(name) = tool {
        let path = which(name);
        checks[name] = json!(path.is_some());
        checks["authenticated"] = json!(path.and_then(|p| probe(&p, false)).unwrap_or(false));
    }
    if native {
        report["publication_ready"] = json!(
            report["local_tools"] == true
                && checks["push_matches_origin"] == true
                && checks["authenticated"] == true
        );
    }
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
