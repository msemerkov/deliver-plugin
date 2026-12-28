//! Optional read-only Codex hooks/list probe, scoped to this cwd and exact registration.
use crate::{chat, profile};
use serde_json::{json, Value};
use std::{
    env,
    io::{BufRead, BufReader, Read, Write},
    os::{fd::OwnedFd, unix::net::UnixStream},
    path::Path,
    process::{Command, Stdio},
    time::{Duration, Instant},
};

fn response(
    lines: &mut std::io::Take<BufReader<UnixStream>>,
    deadline: Instant,
    id: usize,
) -> Option<Value> {
    loop {
        let mut line = Vec::new();
        // Recheck the deadline even on a continuous stream without newlines.
        loop {
            deadline.checked_duration_since(Instant::now())?;
            let bytes = match lines.fill_buf() {
                Ok(bytes) => bytes,
                Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                    std::thread::sleep(Duration::from_millis(5));
                    continue;
                }
                Err(_) => return None,
            };
            if bytes.is_empty() {
                return None;
            }
            let n = bytes
                .iter()
                .position(|b| *b == b'\n')
                .map_or(bytes.len(), |i| i + 1);
            line.extend_from_slice(&bytes[..n]);
            lines.consume(n);
            if line.ends_with(b"\n") {
                break;
            }
        }
        let mut msg = profile::strict(std::str::from_utf8(&line).ok()?)?;
        if msg["id"] == id && msg.get("method").is_none() {
            if msg.get("error").is_some() {
                return None;
            }
            return msg.get_mut("result").map(Value::take);
        }
    }
}

fn probe(cli: &Path, registered: bool) -> Option<(Option<Value>, Option<Value>)> {
    let cwd = env::current_dir().ok()?;
    let deadline = Instant::now() + Duration::from_secs(8);
    let (mut writer, input) = UnixStream::pair().ok()?;
    let (reader, output) = UnixStream::pair().ok()?;
    // On macOS setting SO_RCVTIMEO after peer exit can fail with EINVAL
    // while a complete final reply is still buffered.
    reader.set_nonblocking(true).ok()?;
    let mut child = Command::new(cli)
        .arg("app-server")
        .stdin(OwnedFd::from(input))
        .stdout(OwnedFd::from(output))
        .stderr(Stdio::null())
        .spawn()
        .ok()?;
    let answer = (|| {
        let mut lines = BufReader::new(reader).take(4 * 1024 * 1024);
        let mut request = |id, method: &str, params: Value| {
            let time = deadline.checked_duration_since(Instant::now())?;
            writer.set_write_timeout(Some(time)).ok()?;
            let msg = json!({"id":id,"method":method,"params":params});
            writeln!(writer, "{msg}").ok()?;
            response(&mut lines, deadline, id)
        };
        request(
            0,
            "initialize",
            json!({
                "clientInfo":{"name":"deliver-doctor","version":"1"},
                "capabilities":{"experimentalApi":true}
            }),
        )?
        .as_object()?;
        let hooks = if registered {
            request(1, "hooks/list", json!({"cwds":[cwd]})).and_then(|result| {
                let [entry] = result["data"].as_array()?.as_slice() else {
                    return None;
                };
                if entry["cwd"] != json!(cwd)
                    || entry
                        .get("errors")
                        .is_some_and(|e| e.as_array().is_none_or(|a| !a.is_empty()))
                {
                    return None;
                }
                Some(entry["hooks"].clone())
            })
        } else {
            None
        };
        // An older app-server may support hooks/list but not account/read.
        let account = request(2, "account/read", json!({"refreshToken":false}));
        Some((hooks, account))
    })();
    let _ = child.kill();
    let _ = child.wait();
    answer
}

// Recognize the action independently of its host argument. A missing or
// changed argument must not silently turn an opt-in into terminal-only mode.
fn delivery_command(command: &str) -> bool {
    if chat::codex_gate(command) {
        return true;
    }
    let mut engine = false;
    for word in command.split_ascii_whitespace() {
        let word = word.trim_matches(['\'', '"']);
        if engine && word == "chat-gate" {
            return true;
        }
        engine = word == "deliver-engine" || word.ends_with("/deliver-engine");
    }
    false
}

fn status(path: &Path, command: &str, data: &Value) -> (&'static str, &'static str) {
    let (Ok(source), Some(hooks)) = (path.canonicalize(), data.as_array()) else {
        return ("unknown", "invalid_response");
    };
    let mut exact = None;
    let mut changed = false;
    for hook in hooks
        .iter()
        .filter(|h| h["eventName"] == "userPromptSubmit")
    {
        if hook["command"] == command && hook["sourcePath"] == json!(source) {
            if exact.is_some() {
                return ("unknown", "conflicting_hooks");
            }
            exact = Some(hook);
        } else if hook["enabled"] != false && hook["command"].as_str().is_some_and(delivery_command)
        {
            return (
                "unknown",
                if hook["command"] == command {
                    "source_mismatch"
                } else {
                    "conflicting_hooks"
                },
            );
        } else if hook["sourcePath"] == json!(source) {
            changed = true;
        }
    }
    let Some(hook) = exact else {
        return (
            "unknown",
            if changed {
                "command_mismatch"
            } else {
                "not_listed"
            },
        );
    };
    match (hook["enabled"].as_bool(), hook["trustStatus"].as_str()) {
        (Some(false), _) | (_, Some("disabled")) => ("disabled", "disabled"),
        (Some(true), Some("trusted")) => ("trusted", "trusted"),
        (Some(true), Some("modified")) => ("modified", "modified"),
        (Some(true), Some("untrusted")) => ("untrusted", "untrusted"),
        _ => ("unknown", "invalid_response"),
    }
}

// Read once, distinguishing an absent opt-in hook from a stale or damaged
// registration. Only an absent hook permits a terminal-only installation.
fn registration(path: &Path, command: &str) -> Option<&'static str> {
    if path
        .symlink_metadata()
        .is_err_and(|e| e.kind() == std::io::ErrorKind::NotFound)
    {
        return Some("not_registered");
    }
    let bytes = crate::workspace::read_regular(path).ok()?;
    let data = profile::strict(std::str::from_utf8(&bytes).ok()?)?;
    let Some(hooks) = data.as_object()?.get("hooks") else {
        return Some("not_registered");
    };
    let Some(groups) = hooks.as_object()?.get("UserPromptSubmit") else {
        return Some("not_registered");
    };
    let mut exact = false;
    let mut stale = false;
    for group in groups.as_array()? {
        for hook in group["hooks"].as_array()? {
            let registered = hook["command"].as_str();
            if hook["type"] != "command" {
                if registered.is_some_and(delivery_command) {
                    return None;
                }
                continue;
            }
            let registered = registered.filter(|s| !s.trim().is_empty())?;
            if registered == command {
                if exact {
                    return Some("conflicting_hooks");
                }
                exact = true;
            } else if delivery_command(registered) {
                stale = true;
            }
        }
    }
    Some(match (exact, stale) {
        (false, false) => "not_registered",
        (false, true) => "command_mismatch",
        (true, true) => "conflicting_hooks",
        (true, false) => "registered",
    })
}

pub(super) fn diagnose(command: &str) -> (Value, Value) {
    let config = chat::codex_home().map(|p| p.join("hooks.json"));
    let local = config
        .as_deref()
        .and_then(|path| registration(path, command))
        .unwrap_or("invalid_registration");
    let explicit = env::var_os("DELIVER_CODEX_CLI");
    let (cli, reason) = match explicit.as_deref().map(Path::new) {
        Some(path) if !path.is_absolute() => ("invalid", "cli_invalid"),
        Some(path) if super::executable(path) => ("configured", "probe_failed"),
        Some(path) if path.exists() => ("invalid", "cli_invalid"),
        Some(_) => ("missing", "cli_missing"),
        None if super::which("codex").is_some() => ("unconfigured", "cli_unconfigured"),
        None => ("missing", "cli_missing"),
    };
    let (hooks, account) = explicit
        .as_deref()
        .filter(|_| cli == "configured")
        .and_then(|p| probe(Path::new(p), local == "registered"))
        .unwrap_or_default();
    let login = match account {
        Some(ref result)
            if matches!(
                result["account"]["type"].as_str(),
                Some("chatgpt" | "apiKey")
            ) =>
        {
            "signed_in"
        }
        Some(ref result)
            if result.get("account") == Some(&Value::Null)
                && result["requiresOpenaiAuth"] == true =>
        {
            "signed_out"
        }
        _ => "unknown",
    };
    let (state, reason) = match (local, config.as_ref(), hooks.as_ref()) {
        ("registered", Some(path), Some(data)) => status(path, command, data),
        ("registered", _, _) => ("unknown", reason),
        _ => ("not_registered", local),
    };
    let hint = match reason {
        "trusted" => "",
        "not_registered" => "Chat is optional. Use terminal approvals or opt in during registration.",
        "cli_unconfigured" | "cli_missing" | "cli_invalid" => {
            "Set DELIVER_CODEX_CLI to the absolute path of a trusted Codex CLI, then check /hooks."
        }
        "command_mismatch" | "source_mismatch" | "conflicting_hooks" | "invalid_registration" => {
            "Check CODEX_HOME and repair the registration before reviewing UserPromptSubmit in /hooks."
        }
        _ => {
            "Review UserPromptSubmit and its exact command in /hooks. Restart Codex and rerun doctor in the same project."
        }
    };
    (
        json!({"status":state,"hint":hint,"cli":cli,"reason":reason,"event":"UserPromptSubmit",
            "source":config.and_then(|p|p.to_str().map(str::to_owned)),"expected_command":command}),
        json!({"status":login,"source":if account.is_some(){"codex_account"}else{"unknown"}}),
    )
}

#[test]
fn response_keeps_the_final_frame_after_peer_exit() {
    let (mut writer, reader) = UnixStream::pair().unwrap();
    reader.set_nonblocking(true).unwrap();
    writeln!(writer, "{}", json!({"id":1,"result":{"hooks":[]}})).unwrap();
    drop(writer);
    let mut lines = BufReader::new(reader).take(4096);
    assert_eq!(
        response(&mut lines, Instant::now() + Duration::from_secs(1), 1),
        Some(json!({"hooks":[]}))
    );
}
