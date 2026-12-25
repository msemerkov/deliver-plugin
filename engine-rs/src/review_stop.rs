//! Claude SubagentStop and independent review validation.
use crate::{profile, review, Result};
use regex::Regex;
use serde_json::{json, Value};
use std::{
    io::{self, Read},
    path::{Component, Path, PathBuf},
    sync::LazyLock,
};

const MISSING: &str = "Invalid reviewer output: return message must include the absolute report_path (*.json under .agents/deliver/reports/).";
const INVALID: &str = "Deliver: invalid stop event. Do not accept the report.";

pub fn validate(args: &[String]) -> i32 {
    let Some(path) = args.first().filter(|v| args.len() == 1 && !v.is_empty()) else {
        eprintln!("{}", usage!("validate-review-json", "<report_path>"));
        return 1;
    };
    if let Err(why) = review::read_report(Path::new(path)) {
        eprintln!("{why}");
        return 1;
    }
    0
}

fn report_path(event: &Value) -> Result<PathBuf> {
    // Strip the label separately, so a failed path cannot backtrack into
    // another interpretation of the label or lose its first space-delimited part.
    static LABEL: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?i)^report(?:_path)?[ \t]*[:=][ \t]*").unwrap());
    static FILE: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(
            r#"^((?:[^\r\n`"]*?/)?\.agents/deliver/reports/[^\r\n`"]+\.json)(?:$|[\s`*"',)>]|\.(?:$|\s))"#,
        )
        .unwrap()
    });
    let mut found = None;
    for line in event["last_assistant_message"]
        .as_str()
        .ok_or(MISSING)?
        .lines()
    {
        let line = line.trim_start_matches([' ', '\t']);
        let line = line
            .strip_prefix("- ")
            .or_else(|| line.strip_prefix("* "))
            .unwrap_or(line);
        let line = LABEL.replace(line, "");
        let line = line.trim_start_matches(['`', '*', '"', '<', '(', '\'']);
        let line = line.strip_prefix("file://").unwrap_or(line);
        let Some(m) = FILE.captures(line) else {
            continue;
        };
        let path = Path::new(&m[1]);
        if line.matches(".agents/deliver/reports/").count() != 1
            || path.components().any(|c| c == Component::ParentDir)
            || found.is_some()
        {
            return Err("Invalid reviewer output: ambiguous or unsafe report_path.".into());
        }
        let cwd = event["cwd"].as_str().unwrap_or("");
        found = Some(Path::new(cwd).join(path));
    }
    found.ok_or_else(|| MISSING.into())
}

pub fn reject(why: &str) -> i32 {
    println!(
        "{}",
        json!({"continue":false,"stopReason":why,"systemMessage":why})
    );
    0
}

pub fn hook() -> i32 {
    let mut raw = String::new();
    if io::stdin().read_to_string(&mut raw).is_err() {
        return reject(INVALID);
    }
    let Some(event) = profile::strict(&raw) else {
        return reject(INVALID);
    };
    if event
        .get("hook_event_name")
        .is_some_and(|v| v != "SubagentStop")
    {
        return reject(INVALID);
    }
    let Some(agent) = event["agent_type"].as_str().filter(|v| !v.is_empty()) else {
        return reject(INVALID);
    };
    if ![
        "deliver-spec-reviewer",
        "deliver-code-reviewer",
        "deliver-correctness-reviewer",
    ]
    .iter()
    .any(|role| agent.ends_with(role))
    {
        return 0;
    }
    let retry = match event.get("stop_hook_active") {
        None => false,
        Some(Value::Bool(v)) => *v,
        _ => return reject("Deliver: invalid stop flag. Do not accept the report."),
    };
    // Claude may retry once. Never infer success from the retry flag.
    if let Err(why) = report_path(&event).and_then(|path| review::read_report(&path)) {
        eprintln!("{why}");
        if retry {
            return reject("Deliver: review rejected after retry. Check dependencies and validate the report before proceeding.");
        }
        eprintln!(
            "Deliver: review validation failed. Correct the report and return its path once."
        );
        return 2;
    }
    0
}
