//! Major routes end at publish. A pseudo-terminal acts as the fixture operator.
use super::*;
use std::{
    io::{ErrorKind, Read, Write},
    os::unix::io::{AsRawFd, FromRawFd},
    process::Stdio,
    time::{Duration, Instant},
};

fn approve(f: &Flow, step: &str, approvals: &mut usize) -> Value {
    let s = f.load();
    assert_eq!(s["step"], step);
    assert_ne!(s["config"]["auto_publish"], true);
    let fields = [
        "flow_id",
        "revision",
        "step",
        "host",
        "session_id",
        "snapshot",
        "spec_hash",
        "contract_hash",
        "diff_base",
        "config",
    ];
    let key = hash::digest(&json!(fields.map(|k| &s[k])))[..6].to_uppercase();
    let (mut master, mut slave) = (-1, -1);
    // SAFETY: on success openpty initializes two distinct, owned descriptors.
    let (mut tty, slave) = unsafe {
        assert_eq!(
            libc::openpty(
                &mut master,
                &mut slave,
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                std::ptr::null_mut()
            ),
            0
        );
        (fs::File::from_raw_fd(master), fs::File::from_raw_fd(slave))
    };
    // SAFETY: the owned master is open. Nonblocking reads keep the deadline
    // effective even for a missing prompt or a partial line from the child.
    assert_eq!(
        unsafe { libc::fcntl(tty.as_raw_fd(), libc::F_SETFL, libc::O_NONBLOCK) },
        0
    );
    let path = f.s.root.join("reply");
    let mut child =
        f.s.command(&[
            "event",
            "approve",
            "--flow",
            s["flow_id"].as_str().unwrap(),
            "--rev",
            &s["revision"].to_string(),
            "--id",
            step,
        ])
        .stdin(slave.try_clone().unwrap())
        .stderr(slave)
        .stdout(Stdio::from(fs::File::create(&path).unwrap()))
        .spawn()
        .unwrap();
    let expected = format!("approve {key}");
    let mut prompt = Vec::new();
    let mut replied = false;
    let end = Instant::now() + Duration::from_secs(30);
    loop {
        if !replied {
            let mut chunk = [0; 512];
            match tty.read(&mut chunk) {
                Ok(n) => prompt.extend_from_slice(&chunk[..n]),
                Err(e) if matches!(e.kind(), ErrorKind::WouldBlock | ErrorKind::Interrupted) => {}
                Err(e) if e.raw_os_error() == Some(libc::EIO) => {}
                Err(e) => {
                    let _ = child.kill();
                    let _ = child.wait();
                    panic!("PTY read failed: {e}");
                }
            }
            if prompt.ends_with(b"\n") || prompt.len() > 8192 {
                let text = String::from_utf8_lossy(&prompt);
                let mut requests = text.lines().filter(|l| l.starts_with("approve "));
                let first = requests.next();
                if first.is_some() || prompt.len() > 8192 {
                    if first != Some(expected.as_str())
                        || requests.next().is_some()
                        || !text.contains(step)
                        || prompt.len() > 8192
                    {
                        let _ = child.kill();
                        let _ = child.wait();
                        panic!("unexpected prompt: {text}");
                    }
                    *approvals += 1;
                    if let Err(e) = writeln!(tty, "{expected}") {
                        let _ = child.kill();
                        let _ = child.wait();
                        panic!("PTY write failed: {e}");
                    }
                    replied = true;
                }
            }
        }
        if let Some(status) = child.try_wait().unwrap() {
            assert!(
                replied,
                "{step} ended without the expected confirmation request"
            );
            assert!(status.success(), "{step}: {status}");
            return doc(path);
        }
        if Instant::now() > end {
            let _ = child.kill();
            let _ = child.wait();
            panic!("operator prompt timeout: {step}");
        }
        std::thread::sleep(Duration::from_millis(10));
    }
}
fn check_guide(f: &Flow, v: &Value) {
    let guide = &v["instructions"];
    assert_eq!(guide["actions"], v["expected"]);
    for cmd in ["resume", "handoff"] {
        assert_eq!(&f.cmd(&["--compact", cmd])["instructions"], guide);
    }
    if matches!(v["step"].as_str(), Some("spec_review" | "review")) {
        let roles = v["reports"].as_object().unwrap();
        assert_eq!(
            guide["required_roles"].as_array().unwrap().len(),
            roles.len()
        );
        for role in roles.keys() {
            assert!(guide["required_roles"]
                .as_array()
                .unwrap()
                .contains(&json!(role)));
            let args = ["handoff", "--role", role];
            if role == "deliver-spec-linter" {
                f.call(&args, Some("role_not_allowed_at_step"));
                continue;
            }
            let worker = f.cmd(&args);
            assert_eq!(worker["instructions"]["required_roles"], json!([role]));
            assert_eq!(worker["instructions"]["actions"], json!([]));
            assert!(worker.get("expected").is_none());
            assert!(Path::new(env!("CARGO_MANIFEST_DIR"))
                .parent()
                .unwrap()
                .join(worker["instructions"]["path"].as_str().unwrap())
                .is_file());
        }
    }
}
fn play(route: &str, order: &str) {
    let f = Flow::new();
    let first = order == "tests-first";
    let runner = shell(
        r#"read -r value < product
if [ "$value" = "alice@example.com" ]; then
 printf '<testsuite><testcase name="test.py" file="test.py"/></testsuite>' > "$DELIVER_TEST_REPORT"
else
 printf '<testsuite><testcase name="test.py" file="test.py"><failure type="AssertionError" message="expected normalized output"/></testcase></testsuite>' > "$DELIVER_TEST_REPORT"
 exit 1
fi"#,
    );
    let mut profile = json!({"contracts":["contract.txt"],"build":shell("test -s test.py"),"test":runner,"expected_failure":"expected normalized output"});
    if first {
        profile["regression"] = regression::target();
    } else {
        profile["test"] = shell(r#"read -r value < product; [ "$value" = "alice@example.com" ]"#);
    }
    let mut v = f.start(profile, order, route);
    let mut approvals = 0;
    let mut send = |step: &str, v: &Value| {
        assert_eq!(v["step"], step);
        let next = if step.starts_with("gate_") {
            approve(&f, step, &mut approvals)
        } else {
            f.advance(v)
        };
        check_guide(&f, &next);
        next
    };
    match route {
        "prototype-first" => {
            f.put("product", "preview");
            v = send("spike", &v);
            v = send("gate_spike", &v);
            f.put("product", "initial");
        }
        "contract-first" => {
            f.put("contract.txt", "normalize_email(str) -> str");
            v = send("contract", &v);
            v = send("gate_contract", &v);
        }
        _ => {}
    }
    f.write(
        "spec.md",
        include_str!("../../../evals/fixtures/specs/clean-small-feature.md"),
    );
    v = send("spec", &v);
    assert_eq!(v["reports"].as_object().unwrap().len(), 2);
    assert!(v["reports"]["deliver-spec-linter"].is_string());
    f.report(&v, "deliver-spec-reviewer");
    v = send("spec_review", &v);
    v = send("gate_a", &v);
    if first {
        f.put("test.py", "expected normalized output");
        v = send("red", &v);
        let mut mapping = f.cmd(&["matrix", "--template"]);
        assert_eq!(mapping["format"], "junit");
        mapping["requirements"][0]["tests"] = json!(["test.py"]);
        f.write("matrix.json", &mapping.to_string());
    }
    f.put("product", "alice@example.com");
    v = send("implement", &v);
    if !first {
        f.put("test.py", "expected normalized output");
        v = send("tests", &v);
    }
    v = send("green", &v);
    assert_eq!(v["reports"].as_object().unwrap().len(), 2);
    f.report(&v, "deliver-correctness-reviewer");
    f.event(&v, "review", Some("missing_or_invalid_report"));
    f.report(&v, "deliver-code-reviewer");
    v = send("review", &v);
    let proof = f.cmd(&["evidence"]);
    assert_eq!(proof["blockers"], json!([]));
    assert_eq!(proof["review"]["reviewers"].as_array().unwrap().len(), 2);
    if first {
        assert_eq!(proof["matrix"]["covered"], json!(["B1"]));
        assert_eq!(proof["red"]["reason"], "expected_failure");
    }
    assert_eq!(send("gate_b", &v)["step"], "publish");
    assert_eq!(approvals, if route == "spec" { 2 } else { 3 });
    if route == "contract-first" && first {
        let result = f.cmd(&["matrix"]);
        assert_eq!(result["covered"], json!(["B1"]));
        assert_eq!(result["uncovered"], json!(["B2", "U1"]));
        f.put("contract.txt", "different interface");
        assert_eq!(f.cmd(&["matrix"])["status"], "stale");
    }
    f.s.assert_main_intact();
}
#[test]
fn test_contract_code_first() {
    play("contract-first", "code-first")
}
#[test]
fn test_contract_first() {
    play("contract-first", "tests-first")
}
#[test]
fn test_prototype_first() {
    play("prototype-first", "code-first")
}
#[test]
fn test_prototype_tests_first() {
    play("prototype-first", "tests-first")
}
#[test]
fn test_spec() {
    play("spec", "code-first")
}
#[test]
fn test_spec_tests_first() {
    play("spec", "tests-first")
}
