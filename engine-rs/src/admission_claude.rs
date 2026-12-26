//! Trusted launcher for the installed Claude plugin. Model traffic goes to an
//! operator-managed loopback relay. No inherited settings or user credentials.
use crate::{profile, storage, Result};
use serde_json::{json, Value};
use std::{env, fs, path::Path, process::Command};

#[cfg(target_os = "linux")]
mod linux;

pub struct Claude<'a> {
    cli: &'a str,
    port: u16,
    stage: &'a str,
}

pub fn run(args: &[String]) -> Result<Value> {
    let [job, export, cycle, stage, cli, port, tail @ ..] = args else {
        return Err("bad plan".into());
    };
    let roles = match stage.as_str() {
        "spec" => "deliver-spec-reviewer",
        "combined" => "deliver-correctness-reviewer",
        "major" => "deliver-code-reviewer,deliver-correctness-reviewer",
        _ => return Err("bad plan".into()),
    };
    let port = port.parse::<u16>().map_err(|_| "bad plan")?;
    if port == 0 || !Path::new(cli).is_absolute() {
        return Err("bad plan".into());
    }
    let mut plan = vec![
        job.clone(),
        export.clone(),
        cycle.clone(),
        roles.into(),
        cli.clone(),
    ];
    plan.extend_from_slice(tail);
    crate::admission::execute(&plan, Some(Claude { cli, port, stage }))
}

impl Claude<'_> {
    pub fn command(&self, dir: &Path, task: &Value) -> Result<Command> {
        if !cfg!(any(target_os = "macos", target_os = "linux")) {
            return Err("Claude isolation unavailable".into());
        }
        let engine = env::current_exe().map_err(|_| "no plugin")?;
        let plugin = engine.parent().and_then(Path::parent).ok_or("no plugin")?;
        let repo = dir.join("repo");
        let home = dir.join("profile");
        let cli = Path::new(self.cli)
            .canonicalize()
            .map_err(|_| "missing Claude")?;
        if !plugin.join("hooks/hooks.json").is_file()
            || !plugin.join(".claude-plugin/plugin.json").is_file()
        {
            return Err("no plugin".into());
        }
        fs::create_dir(&home).map_err(|_| "profile unavailable")?;
        #[cfg(not(target_os = "linux"))]
        let mut cmd = {
            let policy = format!(
                r#"(version 1)(allow default)(deny network*)
        (allow network-outbound (remote ip "localhost:{}"))
        (deny file-read-data (subpath "/Users") (subpath (param "PRIVATE")))
        (allow file-read-data (literal (param "CLI")) (subpath (param "TASK")) (subpath (param "PLUGIN")))
        (deny file-write*)(allow file-write* (subpath (param "HOME"))
          (subpath (param "REPORTS")) (literal "/dev/null"))"#,
                self.port
            );
            let mut cmd = Command::new("/usr/bin/sandbox-exec");
            for (key, path) in [
                ("CLI", cli.clone()),
                ("HOME", home.clone()),
                ("PLUGIN", plugin.to_path_buf()),
                ("TASK", dir.to_path_buf()),
                (
                    "PRIVATE",
                    dir.parent()
                        .and_then(Path::parent)
                        .ok_or("bad job")?
                        .to_path_buf(),
                ),
                ("REPORTS", repo.join(".agents/deliver/reports")),
            ] {
                cmd.arg("-D").arg(format!("{key}={}", path.display()));
            }
            cmd.arg("-p").arg(policy).arg(&cli);
            cmd
        };
        #[cfg(target_os = "linux")]
        let mut cmd = linux::command(&cli, plugin, &repo, &home, self.port)
            .map_err(|e| format!("Claude isolation unavailable: {e}"))?;
        let prompt = format!(
            "Delegate exactly one review to {}. Pass these instructions verbatim. \
             Review the exported candidate/ only, using candidate/brief.md for scope and inputs. \
             Stage {}. For major correctness use correctness-only. Write the assigned JSON at {}. \
             Include these report_fields verbatim even in legacy mode: {}. Return exactly {} without commentary.",
            task["role"].as_str().ok_or("invalid role")?,
            self.stage,
            task["file"].as_str().ok_or("invalid path")?,
            task["fields"],
            task["message"].as_str().ok_or("invalid message")?,
        );
        cmd.current_dir(&repo)
            .env_clear()
            .env("HOME", &home)
            .env("TMPDIR", &home)
            .env("CLAUDE_CODE_TMPDIR", &home)
            .env("CLAUDE_TMPDIR", &home)
            .env("PATH", "/usr/bin:/bin")
            .env("CLAUDE_CONFIG_DIR", home.join(".claude"))
            .env("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1")
            .env("DISABLE_AUTOUPDATER", "1")
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .env("GIT_ALLOW_PROTOCOL", "file")
            .env("DELIVER_CLAUDE_ADMISSION", "1")
            .env("ANTHROPIC_API_KEY", "local-relay")
            .env(
                "ANTHROPIC_BASE_URL",
                format!("http://127.0.0.1:{}", self.port),
            )
            .arg("-p")
            .arg(prompt)
            .arg("--session-id")
            .arg(task["session"].as_str().unwrap())
            .arg("--plugin-dir")
            .arg(plugin)
            .args([
                "--setting-sources",
                "",
                "--tools",
                "Agent,Write,Read,Glob,Grep",
                "--allowedTools",
                "Agent",
                "Write",
                "Read",
                "Glob",
                "Grep",
                "--output-format",
                "stream-json",
                "--verbose",
                "--include-hook-events",
            ]);
        Ok(cmd)
    }
}

// Diagnostic only. Decisions always use the complete stream in admission::verify.
pub fn record(dir: &Path, stream: &[u8]) -> Result<()> {
    let mut codes = vec![];
    let mut completed = false;
    for line in std::str::from_utf8(stream)
        .map_err(|_| "invalid stream")?
        .lines()
    {
        let row = profile::strict(line).ok_or("invalid stream")?;
        if row["subtype"] == "hook_response" && row["hook_event"] == "SubagentStop" {
            codes.push(row["exit_code"].as_i64());
        }
        if row["subtype"] == "task_notification" && row["status"] == "completed" {
            completed = true;
        }
    }
    storage::atomic(
        &dir.join("events.json"),
        &json!({"codes":codes,"completed":completed}),
    )
}
