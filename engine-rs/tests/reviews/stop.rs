use super::*;

const REJECT:&str="Deliver: review rejected after retry. Check dependencies and validate the report before proceeding.";
const BAD_FLAG: &str = "Deliver: invalid stop flag. Do not accept the report.";
const BAD_EVENT: &str = "Deliver: invalid stop event. Do not accept the report.";

fn fixture() -> Sandbox {
    let root = Sandbox::new();
    let path = root.0.join(REL);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(path, clean().to_string()).unwrap();
    root
}

fn event(root: &Sandbox, msg: &str) -> Value {
    json!({"hook_event_name":"SubagentStop","cwd":root.0,"agent_type":"deliver:deliver-code-reviewer","last_assistant_message":msg})
}

fn expect(root: &Sandbox, raw: &str, result: &str) {
    let mut child = root
        .command("subagent-stop")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(raw.as_bytes())
        .unwrap();
    let out = child.wait_with_output().unwrap();
    assert_eq!(
        out.status.code(),
        Some(if result == "retry" { 2 } else { 0 }),
        "{raw}: {out:?}"
    );
    match result {
        "retry" => {
            assert!(out.stdout.is_empty());
            assert!(String::from_utf8(out.stderr)
                .unwrap()
                .contains("Correct the report"));
        }
        "accept" => assert!(out.stdout.is_empty() && out.stderr.is_empty(), "{out:?}"),
        reason => assert_eq!(
            serde_json::from_slice::<Value>(&out.stdout).unwrap(),
            json!({"continue":false,"stopReason":reason,"systemMessage":reason})
        ),
    }
}

fn sequence(root: &Sandbox, msg: &str) {
    let mut data = event(root, msg);
    expect(root, &data.to_string(), "retry");
    data["stop_hook_active"] = json!(true);
    expect(root, &data.to_string(), REJECT);
}

#[test]
fn paths() {
    let root = fixture();
    let path = root.0.join(REL).display().to_string();
    for msg in [
        REL.to_owned(),
        path.clone(),
        format!("Report: file://{path}"),
        format!("report_path={REL}"),
        format!("Report: **{path}**"),
        format!("- report_path: `{path}` NO_OBJECTIONS"),
        format!("OK\n* REPORT: {REL}."),
        format!("\"{path}\""),
    ] {
        expect(&root, &event(&root, &msg).to_string(), "accept");
    }
}

#[test]
fn roles() {
    let root = fixture();
    let mut data = event(&root, "missing");
    for role in [CORRECT, "deliver-code-reviewer", "deliver-spec-reviewer"] {
        data["agent_type"] = json!(format!("plugin:{role}"));
        expect(&root, &data.to_string(), "retry");
    }
    data["agent_type"] = json!("deliver-implementer");
    expect(&root, &data.to_string(), "accept");
}

#[test]
fn retry_reopens_same_file() {
    let root = fixture();
    let path = root.0.join(REL);
    fs::write(
        &path,
        json!({"verdict":"NO_OBJECTIONS","issues":[issue()]}).to_string(),
    )
    .unwrap();
    sequence(&root, REL);
    let mut data = event(&root, REL);
    data["stop_hook_active"] = json!(true);
    fs::write(&path, clean().to_string()).unwrap();
    expect(&root, &data.to_string(), "accept");
    fs::remove_file(path).unwrap();
    expect(&root, &data.to_string(), REJECT);
}

#[test]
fn invalid_flag() {
    let root = fixture();
    for flag in [json!(1), json!("false"), Value::Null] {
        let mut data = event(&root, REL);
        data["stop_hook_active"] = flag;
        expect(&root, &data.to_string(), BAD_FLAG);
    }
}

#[test]
fn bad_path() {
    let root = fixture();
    for msg in [
        "",
        "NO_OBJECTIONS",
        &format!("`{} missing.json`", root.0.join(REL).display()),
        &REL.replace("My", "Other"),
    ] {
        sequence(&root, msg);
    }
}
#[test]
fn objections_are_valid() {
    let root = fixture();
    fs::write(
        root.0.join(REL),
        json!({"verdict":"OBJECTIONS","issues":[issue()]}).to_string(),
    )
    .unwrap();
    expect(&root, &event(&root, REL).to_string(), "accept");
}
#[test]
fn malformed() {
    let root = fixture();
    fs::write(root.0.join(REL), "{").unwrap();
    sequence(&root, REL);
}
#[test]
fn ambiguous_or_unsafe() {
    let root = fixture();
    for msg in [
        format!("{REL}\n{REL}"),
        format!("{REL}.bak"),
        REL.replace("check", "../reports/check"),
    ] {
        expect(&root, &event(&root, &msg).to_string(), "retry");
    }
    let mut data = event(&root, REL);
    data["hook_event_name"] = json!("Stop");
    for raw in [
        "{",
        "{}",
        r#"{"agent_type":"a","agent_type":"a"}"#,
        &data.to_string(),
    ] {
        expect(&root, raw, BAD_EVENT);
    }
}
