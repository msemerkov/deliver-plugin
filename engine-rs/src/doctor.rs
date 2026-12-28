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

pub fn doctor(root: &Path, native: bool) -> Result<Value> {
    let binary = if native {
        env::current_exe().map_err(|_| "missing engine")?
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
    if present("CLAUDE_PLUGIN_ROOT") {
        checks["claude_session"] = json!(present("DELIVER_SESSION_ID"));
        checks["claude_hooks_manifest"] = json!(if native {
            env::var_os("CLAUDE_PLUGIN_ROOT")
                .and_then(|p| Path::new(&p).canonicalize().ok())
                .as_deref()
                == Some(root)
                && manifest(root, &cmd) == Some(true)
        } else {
            root.join("hooks/hooks.json").is_file()
        });
    } else {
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
    if native {
        report["client_ready"] = json!(checks.as_object().unwrap().values().all(|v| v == true));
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
    report["ok"] = json!(tool.is_some() && checks.as_object().unwrap().values().all(|v| v == true));
    report["checks"] = checks;
    report["forge_cli"] = json!(tool);
    report["authentication"] = json!(if tool.is_some() {
        "cli_status"
    } else {
        "unknown_forge"
    });
    Ok(report)
}
