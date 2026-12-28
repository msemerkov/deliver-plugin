//! Fixture for a local reviewer and SubagentStop stream. The launcher waits
//! for the complete stream before emitting it, so no client or model is used.
use super::*;
use std::ffi::CString;
use std::os::unix::ffi::OsStrExt;

pub(super) const LAUNCHER: &str = r#"#!/bin/sh
set -eu
[ "$1" = "$PWD/assignment.json" ]
: > ready
i=0
while [ ! -f stream ]; do
  [ "$i" -lt 500 ] || exit 90
  if [ -f abort ]; then kill -KILL "$$"; fi
  if [ -f finish ]; then : > stopped; exit 0; fi
  /bin/sleep 0.02
  i=$((i + 1))
done
exec /bin/cat stream
"#;

pub(super) fn response(dir: &Path, case: &str) {
    let task = load(dir.join("assignment.json"));
    let file = dir.join("repo").join(REPORT);
    assert_eq!(task["file"], json!(file));
    assert_eq!(task["repo"], json!(dir.join("repo")));
    assert_eq!(task["message"], format!("report_path: {REPORT}"));
    let mut report = task["fields"].clone();
    let role = report["reviewer"].as_str().unwrap();
    assert_eq!(dir.file_name().unwrap().to_str().unwrap(), role);
    assert_eq!(task["role"], format!("deliver:{role}"));
    let case = if case == "objections" && role != CODE {
        "valid"
    } else {
        case
    };
    let abort = case == "abort" && role != CODE;
    report["verdict"] = json!("NO_OBJECTIONS");
    report["issues"] = json!([]);
    match case {
        "cycle" => report[case] = json!(true),
        "snapshot_sha256" | "job_id" | "reviewer" | "issues" => report[case] = json!("wrong"),
        "objections" => {
            report["verdict"] = json!("OBJECTIONS");
            report["issues"] = json!([{"id":"1","severity":"MAJOR","owner":"tester","location":"","rule":"","summary":"defect","fix":"","source":"reviewer"}]);
        }
        _ => {}
    }
    let mut raw = report.to_string();
    if case == "duplicate" {
        raw.insert_str(1, r#""verdict":"OBJECTIONS","#);
    }
    if case == "large" {
        raw.push_str(&" ".repeat(1 << 20));
    }
    let mut meta = json!({"session":task["session"],"agent":"a","role":task["role"],"active":false,"message":task["message"],"digest":hash(raw.as_bytes())});
    if let Some(key) = case.strip_prefix("meta-") {
        meta[key] = json!("other");
    }
    if case == "swap" {
        raw.push(' ');
    }
    fs::write(&file, raw).unwrap();
    if abort {
        fs::write(dir.join("abort"), "").unwrap();
        return;
    }
    let other = file.with_extension("other");
    match case {
        "missing" => fs::remove_file(&file).unwrap(),
        "link" => {
            fs::rename(&file, &other).unwrap();
            symlink(&other, &file).unwrap();
        }
        "hardlink" => fs::hard_link(&file, &other).unwrap(),
        "fifo" => {
            fs::remove_file(&file).unwrap();
            let c = CString::new(file.as_os_str().as_bytes()).unwrap();
            // SAFETY: c is a live NUL-terminated path in the private fixture.
            assert_eq!(unsafe { libc::mkfifo(c.as_ptr(), 0o600) }, 0);
        }
        "snapshot" => fs::write(
            dir.parent().unwrap().parent().unwrap().join("export/new"),
            "",
        )
        .unwrap(),
        "candidate" => fs::write(dir.join("repo/candidate/new"), "").unwrap(),
        _ => {}
    }
    let start = json!({"subtype":"task_started","task_id":"a","subagent_type":task["role"]});
    let opened = json!({"subtype":"hook_started","hook_event":"SubagentStop","hook_id":"h"});
    let response = json!({"subtype":"hook_response","hook_event":"SubagentStop","hook_id":"h","exit_code":0,"outcome":"success","stdout":"","stderr":meta.to_string()});
    let end = json!({"subtype":"task_notification","task_id":"a","status":"completed","summary":task["message"]});
    let result = json!({"type":"result","subtype":"success","is_error":false});
    let mut rows = vec![start, opened, response, end, result];
    for row in &mut rows {
        if row.get("type").is_none() {
            row["type"] = json!("system");
        }
        row["session_id"] = task["session"].clone();
    }
    match case {
        "skip" => {
            rows.drain(1..3);
        }
        "agent" => rows[3]["task_id"] = json!("b"),
        "foreign" => rows[2]["session_id"] = json!("other"),
        "refusal" => rows[2]["stdout"] = json!(r#"{"continue":false}"#),
        "exit" => rows[2]["exit_code"] = json!(127),
        "path" => rows[3]["summary"] = json!(format!("report_path: {REPORT}.other")),
        "silent" => rows[2]["stderr"] = json!(""),
        "truncated" => {
            rows.pop();
        }
        "failed" => {
            let mut result = rows[4].clone();
            result["is_error"] = json!(true);
            rows.insert(0, result);
        }
        "multi" => rows.push(rows[4].clone()),
        "retry" | "reused" | "flag" | "third" | "order" => {
            let mut second = rows[1..3].to_vec();
            if case != "reused" {
                for row in &mut second {
                    row["hook_id"] = json!("second");
                }
            }
            meta["active"] = json!(case != "flag");
            second[1]["stderr"] = json!(meta.to_string());
            rows[2]["exit_code"] = json!(2);
            rows[2]["outcome"] = json!("error");
            rows.splice(3..3, second);
            if case == "third" {
                let extra = rows[1..3].to_vec();
                rows.splice(3..3, extra);
            }
            if case == "order" {
                rows.swap(1, 2);
            }
        }
        _ => {}
    }
    let stream = rows
        .iter()
        .map(Value::to_string)
        .collect::<Vec<_>>()
        .join("\n")
        + "\n";
    fs::write(dir.join("tmp"), stream).unwrap();
    fs::rename(dir.join("tmp"), dir.join("stream")).unwrap();
}
