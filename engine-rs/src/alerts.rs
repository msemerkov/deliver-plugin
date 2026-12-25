//! Local best-effort notifications. A claim is shared with Python and watchdog.
use crate::{canonical::digest, doctor, runner, view, Result};
use serde_json::{json, Value};
use std::{
    env,
    fs::{self, File},
    path::Path,
    process::Command,
    time::Duration,
};

fn message(event: &str, ticket: &str, detail: &str) -> Result<(&'static str, String)> {
    let title = if event == "completed" {
        "Deliver"
    } else {
        "Deliver — ждёт тебя"
    };
    let ticket = if ticket.is_empty() {
        "NO_TICKET"
    } else {
        ticket
    };
    let prefix = format!("deliver [{ticket}]");
    let extra = if detail.is_empty() {
        String::new()
    } else {
        format!(": {detail}")
    };
    let suffix = if detail.is_empty() {
        String::new()
    } else {
        format!(" ({detail})")
    };
    let mut msg = match event {
        "completed" => format!("{prefix} — проверки CI завершены успешно"),
        "engine-error" => format!("{prefix} — ошибка, проверь состояние задачи"),
        "drift" => format!("{prefix} — статус на GitHub отличается, проверь reconcile --dry-run"),
        "stalled" => format!("{prefix} — нет прогресса, проверь состояние задачи"),
        "gate-a" => format!("{prefix}: Gate A — ждёт тебя (проверь спеку{extra})"),
        "gate-b" => format!("{prefix}: Gate B — ждёт тебя (проверь diff и ревью{extra})"),
        "cycle-limit" => format!("{prefix}: стоп после 3 циклов{suffix} — ждёт тебя"),
        "pipeline-failed" => format!("{prefix}: пайплайн требует внимания{suffix} — ждёт тебя"),
        "" => {
            return Err(usage!(
                "notify-gate",
                "<gate-a|gate-b|cycle-limit|",
                "pipeline-failed|completed|engine-error|stalled|drift> <ticket> [detail]"
            )
            .into())
        }
        _ => {
            return Err(format!(
                "Unknown event: {event} (expected: gate-a, gate-b, cycle-limit, pipeline-failed)"
            ))
        }
    };
    if msg.chars().nth(180).is_some() {
        msg = msg.chars().take(177).collect();
        msg.push_str("...");
    }
    Ok((title, msg))
}

fn dry() -> bool {
    env::var_os("DELIVER_NOTIFY_DRY_RUN").is_some_and(|v| v == "1")
}

fn deliver(title: &str, msg: &str) -> bool {
    if dry() {
        return true;
    }
    let mut cmd;
    if let Some(path) = doctor::which("osascript") {
        cmd = Command::new(path);
        cmd.args([
            "-e",
            "on run argv",
            "-e",
            "display notification (item 1 of argv) with title (item 2 of argv)",
            "-e",
            "end run",
            "--",
            msg,
            title,
        ]);
    } else if let Some(path) = doctor::which("notify-send") {
        cmd = Command::new(path);
        cmd.args([title, msg]);
    } else {
        return true;
    }
    // Like notify-gate.sh, ignore desktop exit status. Timeout releases the claim.
    runner::run(cmd, Duration::from_secs(5)).is_ok_and(|o| o.code.is_some())
}

pub fn cli(args: &[String]) -> Result<()> {
    let arg = |i: usize| args.get(i).map_or("", String::as_str);
    let (title, msg) = message(arg(0), arg(1), arg(2))?;
    if dry() {
        println!("{title}: {msg}");
    } else {
        deliver(title, &msg);
        println!("{msg}");
    }
    Ok(())
}

pub fn notice_fields(s: &Value) -> Value {
    let mut row = view::select(s, "worktree flow_id revision branch data_class");
    row["notifications"] = s["config"]["notifications"].clone();
    row
}

pub fn enabled(row: &Value) -> bool {
    row["data_class"] == "live" && row["notifications"] != false
}

pub fn emit(row: &Value, event: &str) -> bool {
    if !enabled(row) {
        return false;
    }
    let (Some(root), Some(branch)) = (row["worktree"].as_str(), row["branch"].as_str()) else {
        return false;
    };
    let Ok((title, msg)) = message(event, &branch.chars().take(80).collect::<String>(), "") else {
        return false;
    };
    let dir = Path::new(root).join(".agents/deliver");
    if dir.ancestors().any(Path::is_symlink) {
        return false;
    }
    let key = digest(&json!([row["flow_id"], row["revision"], event]));
    let marker = dir.join(format!("notice-{key}"));
    if File::create_new(&marker).is_err() {
        return false;
    }
    if deliver(title, &msg) {
        return true;
    }
    let _ = fs::remove_file(marker);
    false
}

fn transition(s: &Value) -> Option<&'static str> {
    let rows = s["journal"].as_array()?;
    let (row, prior) = rows.split_last()?;
    if s["step"] == "done" {
        return Some("completed");
    }
    if s["step"] != "blocked"
        && !matches!(
            row["reason"].as_str(),
            Some("failed" | "check_failed" | "manual")
        )
    {
        return None;
    }
    if row["step"] == "ci"
        && prior
            .last()
            .is_some_and(|prev| prev["reason"] == row["reason"])
    {
        return None;
    }
    Some("engine-error")
}

pub fn notify(s: &Value, error: bool) {
    if s["mode"] == "enforce" {
        if let Some(event) = if error {
            Some("engine-error")
        } else {
            transition(s)
        } {
            emit(&notice_fields(s), event);
        }
    }
}

// Called only for the final sample. Keep the identity seen under lock,
// but bind the claim to the revision returned by the committed transition.
pub fn stall(mut row: Value, result: &Value, polls: u64) -> Option<Value> {
    if polls < 120
        || result["task_budget"]["paused"] == true
        || !matches!(result["ci_status"].as_str(), Some("pending" | "running"))
    {
        return None;
    }
    row["revision"] = result["revision"].clone();
    Some(row)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn stall_boundary() {
        let row = json!({"revision":119});
        let mut result = json!({"revision":120,"ci_status":"pending"});
        assert!(stall(row.clone(), &result, 119).is_none());
        for status in ["running", "pending"] {
            result["ci_status"] = json!(status);
            assert_eq!(stall(row.clone(), &result, 120).unwrap()["revision"], 120);
        }
        result["task_budget"] = json!({"paused":true});
        assert!(stall(row.clone(), &result, 120).is_none());
        result["task_budget"] = Value::Null;
        result["ci_status"] = json!("success");
        assert!(stall(row, &result, 120).is_none());
    }

    #[test]
    fn transition_reasons() {
        let mut s = json!({"step":"green","journal":[{"reason":"ok"}]});
        assert_eq!(transition(&s), None);
        for reason in ["manual", "check_failed", "failed"] {
            s["journal"][0]["reason"] = json!(reason);
            assert_eq!(transition(&s), Some("engine-error"));
        }
        s["step"] = json!("blocked");
        s["journal"][0]["reason"] = json!("cycle_limit");
        assert_eq!(transition(&s), Some("engine-error"));
    }
}
