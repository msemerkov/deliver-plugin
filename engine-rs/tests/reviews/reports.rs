use super::*;
use std::time::{Duration, Instant};

const VALIDATE: &str = "validate-review-json";
const ISSUE: &str = "every issue must have id, severity (BLOCKER|MAJOR|MINOR), owner (implementer|tester|orchestrator), location, rule, summary, fix and source";
const OBJECTION: &str = "verdict NO_OBJECTIONS cannot contain BLOCKER or MAJOR issues";
const MINOR: &str = "verdict OBJECTIONS requires at least one BLOCKER or MAJOR issue";

// Exact diagnostics are part of the old jq validator's public contract.
fn check(root: &Sandbox, doc: Value, why: &str) {
    let path = root.0.join(REL);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(&path, doc.to_string()).unwrap();
    let out = root.run(
        VALIDATE,
        &[path.to_str().unwrap()],
        i32::from(!why.is_empty()),
    );
    assert!(out.stdout.is_empty());
    let expected = if why.is_empty() {
        String::new()
    } else {
        format!(
            "Review report {} failed schema validation: {why}\n",
            path.display()
        )
    };
    assert_eq!(String::from_utf8(out.stderr).unwrap(), expected, "{doc}");
}

#[test]
fn absolute_report_rejects_linked_ancestors() {
    let root = Sandbox::new();
    check(&root, clean(), "");
    let alias = root.0.join("alias");
    symlink(root.0.join("My Project"), &alias).unwrap();
    let linked = alias.join(".agents/deliver/reports/check one.json");
    root.run(VALIDATE, &[linked.to_str().unwrap()], 1);
    check(&root, clean(), "");
}

#[test]
fn metadata() {
    let root = Sandbox::new();
    for doc in [Value::Null, json!(false), json!([])] {
        check(&root, doc, "root must be a JSON object");
    }
    check(
        &root,
        json!({}),
        "verdict must be NO_OBJECTIONS or OBJECTIONS",
    );
    check(&root, clean(), "");
    check(
        &root,
        json!({"issues":[issue()],"verdict":"NO_OBJECTIONS"}),
        OBJECTION,
    );
    check(&root, json!({"issues":[],"verdict":"OBJECTIONS"}), MINOR);
    check(
        &root,
        json!({"issues":[null],"verdict":"NO_OBJECTIONS"}),
        ISSUE,
    );
    check(
        &root,
        json!({"issues":null,"verdict":"NO_OBJECTIONS"}),
        "issues must be an array",
    );
    check(
        &root,
        json!({"issues":[],"verdict":"NO_OBJECTIONS","extra":{"k":true}}),
        "",
    );
    for key in [
        "reviewer",
        "mode",
        "diff_base",
        "created_at",
        "positive_notes",
        "merged_from",
    ] {
        let list = matches!(key, "positive_notes" | "merged_from");
        for value in [
            Value::Null,
            json!(false),
            json!(42),
            json!(""),
            json!(["a"]),
            json!([null]),
        ] {
            let why = if list && value != json!(["a"]) {
                format!("{key} must be an array of strings")
            } else if !list && value != "" {
                format!("{key} must be a string")
            } else {
                String::new()
            };
            let mut doc = clean();
            doc[key] = value;
            check(&root, doc, &why);
        }
    }
}

#[test]
fn required_fields() {
    let root = Sandbox::new();
    for key in issue().as_object().unwrap().keys() {
        for value in [Value::Null, json!(42), json!("")] {
            let mut finding = issue();
            let valid = value == "" && matches!(key.as_str(), "location" | "rule" | "fix");
            if value.is_null() {
                finding.as_object_mut().unwrap().remove(key);
            } else {
                finding[key] = value;
            }
            check(
                &root,
                json!({"issues":[finding],"verdict":"OBJECTIONS"}),
                if valid { "" } else { ISSUE },
            );
        }
    }
}

#[test]
fn severity_and_confidence() {
    let root = Sandbox::new();
    for severity in ["BLOCKER", "MAJOR", "MINOR"] {
        for confidence in [
            json!("CONFIRMED"),
            json!("PLAUSIBLE"),
            json!("unknown"),
            Value::Null,
        ] {
            for verdict in ["NO_OBJECTIONS", "OBJECTIONS"] {
                let mut finding = issue();
                finding["severity"] = json!(severity);
                finding["confidence"] = confidence.clone();
                let why = match (confidence.as_str(), severity, verdict) {
                    (None | Some("unknown"), _, _) => {
                        "issue.confidence must be CONFIRMED or PLAUSIBLE"
                    }
                    (Some("PLAUSIBLE"), "BLOCKER" | "MAJOR", _) => {
                        "PLAUSIBLE issues must be capped at MINOR severity"
                    }
                    (_, "MINOR", "OBJECTIONS") => MINOR,
                    (_, "BLOCKER" | "MAJOR", "NO_OBJECTIONS") => OBJECTION,
                    _ => "",
                };
                check(
                    &root,
                    json!({"verdict":verdict,"reviewer":CORRECT,"issues":[finding]}),
                    why,
                );
            }
        }
    }
    for role in ["reviewer", "source"] {
        let mut doc = json!({"issues":[issue()],"verdict":"OBJECTIONS"});
        if role == "reviewer" {
            doc["reviewer"] = json!(CORRECT);
        } else {
            doc["issues"][0]["source"] = json!(CORRECT);
        }
        check(
            &root,
            doc,
            "deliver-correctness-reviewer issues must include confidence (CONFIRMED or PLAUSIBLE)",
        );
    }
    for sources in [
        json!([]),
        json!(["ok"]),
        json!([""]),
        json!([null]),
        json!(false),
        Value::Null,
    ] {
        let mut finding = issue();
        let valid = sources == json!([]) || sources == json!(["ok"]);
        finding["sources"] = sources;
        check(
            &root,
            json!({"issues":[finding],"verdict":"OBJECTIONS"}),
            if valid {
                ""
            } else {
                "issue.sources must be an array of nonempty strings"
            },
        );
    }
}

#[test]
fn invalid_documents() {
    let root = Sandbox::new();
    for bytes in [
        b"".as_slice(),
        b"{}",
        b"[",
        b"\xff",
        br#"{"verdict":"NO_OBJECTIONS","issues":[]}{}"#,
    ] {
        fs::write(root.0.join("report"), bytes).unwrap();
        root.run(VALIDATE, &["report"], 1);
    }
    for value in ["NaN", "Infinity", "1e999", r#""\ud800""#] {
        let text = format!(r#"{{"verdict":"NO_OBJECTIONS","issues":[],"value":{value}}}"#);
        fs::write(root.0.join("report"), text).unwrap();
        root.run(VALIDATE, &["report"], 1);
    }
}

#[test]
fn duplicate_keys() {
    let root = Sandbox::new();
    for raw in [
        r#"{"verdict":"OBJECTIONS","verdict":"NO_OBJECTIONS","issues":[]}"#,
        r#"{"verdict":"NO_OBJECTIONS","issues":[],"ext":{"a":1,"a":2}}"#,
    ] {
        fs::write(root.0.join("report"), raw).unwrap();
        root.run(VALIDATE, &["report"], 1);
    }
}

#[test]
fn unsafe_files() {
    let root = Sandbox::new();
    let path = root.0.join(REL);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    root.run(VALIDATE, &[REL], 1);
    root.run(VALIDATE, &[path.parent().unwrap().to_str().unwrap()], 1);
    let name = std::ffi::CString::new(path.as_os_str().as_encoded_bytes()).unwrap();
    // SAFETY: name is NUL terminated and remains alive during mkfifo.
    assert_eq!(unsafe { libc::mkfifo(name.as_ptr(), 0o600) }, 0);
    let mut child = root
        .command(VALIDATE)
        .arg(REL)
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    let start = Instant::now();
    loop {
        if let Some(status) = child.try_wait().unwrap() {
            assert_eq!(status.code(), Some(1));
            break;
        }
        if start.elapsed() > Duration::from_secs(5) {
            let _ = child.kill();
            let _ = child.wait();
            panic!("validator blocked reading FIFO");
        }
        std::thread::sleep(Duration::from_millis(10));
    }
    fs::remove_file(&path).unwrap();
    fs::write(root.0.join("file"), clean().to_string()).unwrap();
    symlink(root.0.join("file"), &path).unwrap();
    root.run(VALIDATE, &[REL], 1);
    fs::remove_file(path).unwrap();
    check(&root, clean(), "");
    symlink(root.0.join("My Project"), root.0.join("link")).unwrap();
    root.run(
        VALIDATE,
        &["link/.agents/deliver/reports/check one.json"],
        1,
    );
}
#[test]
fn usage() {
    let root = Sandbox::new();
    check(&root, clean(), "");
    for args in [&[][..], &[""], &[REL, REL]] {
        root.run(VALIDATE, args, 1);
    }
}
