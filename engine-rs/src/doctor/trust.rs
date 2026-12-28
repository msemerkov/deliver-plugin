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
            let time = deadline.checked_duration_since(Instant::now())?;
            lines
                .get_ref()
                .get_ref()
                .set_read_timeout(Some(time))
                .ok()?;
            let bytes = lines.fill_buf().ok()?;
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
            return msg.get_mut("result").map(Value::take);
        }
    }
}

fn hooks(cli: &Path) -> Option<Value> {
    let cwd = env::current_dir().ok()?;
    let deadline = Instant::now() + Duration::from_secs(8);
    let (mut writer, input) = UnixStream::pair().ok()?;
    let (reader, output) = UnixStream::pair().ok()?;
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
        )?;
        let result = request(1, "hooks/list", json!({"cwds":[cwd]}))?;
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
    })();
    let _ = child.kill();
    let _ = child.wait();
    answer
}

fn status(path: &Path, command: &str) -> Option<&'static str> {
    let cli = env::var_os("DELIVER_CODEX_CLI")?;
    let cli = Path::new(&cli);
    if !cli.is_absolute() {
        return None;
    }
    let source = path.canonicalize().ok()?;
    let data = hooks(cli)?;
    let hooks = data.as_array()?;
    if hooks.iter().any(|h| {
        h["eventName"] == "userPromptSubmit"
            && h["enabled"] == true
            && h["command"].as_str().is_some_and(chat::codex_gate)
            && (h["command"] != command || h["sourcePath"] != json!(source))
    }) {
        return None;
    }
    let mut matches = hooks.iter().filter(|h| {
        h["eventName"] == "userPromptSubmit"
            && h["command"] == command
            && h["sourcePath"] == json!(source)
    });
    let hook = matches.next()?;
    if matches.next().is_some() {
        return None;
    }
    if hook["enabled"] != true {
        return Some("disabled");
    }
    match hook["trustStatus"].as_str()? {
        "trusted" => Some("trusted"),
        "modified" => Some("modified"),
        "untrusted" => Some("untrusted"),
        "disabled" => Some("disabled"),
        _ => None,
    }
}

pub(super) fn diagnose(command: &str) -> Value {
    let config = chat::codex_home().map(|p| p.join("hooks.json"));
    let status = match config.filter(|path| chat::registered_command(path, command) == Some(true)) {
        Some(path) => status(&path, command).unwrap_or("unknown"),
        None => "not_registered",
    };
    let hint = match status {
        "trusted" => "",
        "not_registered" => "Check the opt-in chat hook installation.",
        "unknown" => {
            "Set DELIVER_CODEX_CLI to the absolute path of a trusted Codex CLI and check /hooks."
        }
        _ => "Review the Deliver command and permissions in Codex /hooks before chat approvals.",
    };
    json!({"status":status,"hint":hint})
}

// An absent opt-in hook is fine. An invalid or conflicting registration
// must not silently downgrade a chat configuration to terminal-only.
pub(super) fn no_delivery_hook() -> bool {
    fn absent(path: &Path) -> Option<bool> {
        if path
            .symlink_metadata()
            .is_err_and(|e| e.kind() == std::io::ErrorKind::NotFound)
        {
            return Some(true);
        }
        let bytes = crate::workspace::read_regular(path).ok()?;
        let data = profile::strict(std::str::from_utf8(&bytes).ok()?)?;
        let Some(hooks) = data.as_object()?.get("hooks") else {
            return Some(true);
        };
        let Some(groups) = hooks.as_object()?.get("UserPromptSubmit") else {
            return Some(true);
        };
        for group in groups.as_array()? {
            for hook in group["hooks"].as_array()? {
                if hook["type"] == "command" && hook["command"].as_str()?.trim().is_empty() {
                    return Some(false);
                }
                if hook["command"].as_str().is_some_and(chat::codex_gate) {
                    return Some(false);
                }
            }
        }
        Some(true)
    }
    chat::codex_home().is_some_and(|p| absent(&p.join("hooks.json")) == Some(true))
}
