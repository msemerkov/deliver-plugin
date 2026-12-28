use crate::shared::{digest, load, persist, state, Run};
use serde_json::{json, Value};
use std::{
    fs,
    io::Write,
    os::unix::{fs::PermissionsExt, io::FromRawFd},
    path::{Component, Path},
    process::{Command, Output, Stdio},
    time::{Duration, Instant},
};

fn setup(name: &str) -> Run {
    let exe = Path::new(env!("CARGO_BIN_EXE_deliver-engine"))
        .canonicalize()
        .unwrap();
    let plugin = exe
        .ancestors()
        .find(|p| p.ends_with("engine-rs"))
        .and_then(Path::parent)
        .unwrap_or(Path::new(""));
    Run::new(name, plugin)
}

fn terminal(cmd: &mut Command, reply: &str) -> Output {
    let (mut master, mut slave) = (-1, -1);
    // SAFETY: successful openpty returns a pair of unique file descriptors.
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
    let mut child = cmd
        .stdin(slave.try_clone().unwrap())
        .stderr(slave)
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    writeln!(tty, "{reply}").unwrap();
    let start = Instant::now();
    loop {
        if child.try_wait().unwrap().is_some() {
            return child.wait_with_output().unwrap();
        }
        if start.elapsed() > Duration::from_secs(10) {
            let _ = child.kill();
            let _ = child.wait();
            panic!("operator prompt timeout");
        }
        std::thread::sleep(Duration::from_millis(10));
    }
}

fn prepare(t: &Run, call: &Value) {
    if let Some(fields) = call["setup"].as_object() {
        let mut doc = state(&t.path);
        for (k, v) in fields {
            doc[k] = v.clone();
        }
        persist(&t.path, &doc);
    }
    if let Some(edits) = call["edits"].as_object() {
        for (name, content) in edits {
            let path = if name == "../main/product" {
                t.s.main.join("product")
            } else {
                assert!(Path::new(name)
                    .components()
                    .all(|c| matches!(c, Component::Normal(_))));
                t.s.wt.join(name)
            };
            if let Some(data) = content.as_str() {
                fs::create_dir_all(path.parent().unwrap()).unwrap();
                fs::write(&path, data).unwrap();
                fs::set_permissions(path, fs::Permissions::from_mode(0o644)).unwrap();
            } else {
                assert_eq!(content, &Value::Null);
                fs::remove_file(path).unwrap();
            }
        }
    }
}

fn command(t: &Run, call: &Value) -> Command {
    let args: Vec<_> = call["args"]
        .as_array()
        .unwrap()
        .iter()
        .map(|a| a.as_str().unwrap())
        .collect();
    let mut cmd = t.s.command(&args);
    cmd.env_remove("DELIVER_SESSION_ID");
    cmd
}

fn check(t: &Run, call: &Value) {
    let raw = fs::read(&t.path).unwrap();
    let mut doc = state(&t.path);
    let mut cmd = command(t, call);
    let reply = call["reply"].as_str();
    let out = if let Some(token) = reply {
        terminal(&mut cmd, token)
    } else {
        cmd.output().unwrap()
    };
    assert_eq!(
        out.status.code(),
        Some(i32::from(call["error"] == true)),
        "{:?} {out:?}",
        call["args"]
    );
    if out.status.success() {
        assert!(out.stderr.is_empty())
    } else {
        assert!(out.stdout.is_empty())
    }
    let current = state(&t.path);
    if let Some(expected) = call.get("view") {
        let mut view: Value = serde_json::from_slice(if out.status.success() {
            &out.stdout
        } else {
            &out.stderr
        })
        .unwrap();
        if let Some(b) = view.get_mut("task_budget") {
            let at = |row: &Value| {
                chrono::DateTime::parse_from_rfc3339(row["at"].as_str().unwrap()).unwrap()
            };
            let rows = current["journal"].as_array().unwrap();
            let delta = (at(rows.last().unwrap()) - at(&rows[0])).num_seconds();
            assert!((b["used"]["seconds"].as_i64().unwrap() - delta).abs() <= 1);
            b["used"]["seconds"] = expected["task_budget"]["used"]["seconds"].clone();
        }
        assert_eq!(view, *expected, "{:?}", call["args"]);
    } else {
        assert_eq!(reply, Some("no"));
        assert!(!out.status.success());
    }
    if let Some(entry) = call.get("entry") {
        assert_eq!(
            current["revision"].as_u64().unwrap(),
            doc["revision"].as_u64().unwrap() + 1
        );
        for (k, v) in call["set"].as_object().unwrap() {
            doc[k] = v.clone();
        }
        if let Some(keys) = call["remove"].as_array() {
            for k in keys {
                doc.as_object_mut()
                    .unwrap()
                    .remove(k.as_str().unwrap())
                    .unwrap();
            }
        }
        let mut row = entry.clone();
        if row["type"] == "spec_review" && doc["mode"] == "enforce" {
            // The linter embeds its own timestamp in the report.
            let docs: Vec<_> = row["evidence"]["reviewers"]
                .as_array()
                .unwrap()
                .iter()
                .map(|role| {
                    let name = format!(
                        "{}-{}-{}.json",
                        doc["flow_id"].as_str().unwrap(),
                        call["args"][5].as_str().unwrap(),
                        role.as_str().unwrap()
                    );
                    load(&t.s.data.join("reports").join(name))
                })
                .collect();
            row["evidence"]["reports_hash"] = json!(digest(&json!(docs)));
        }
        let actual = current["journal"].as_array().unwrap().last().unwrap();
        row["at"] = actual["at"].clone();
        doc["journal"].as_array_mut().unwrap().push(row);
        for (k, v) in doc.as_object().unwrap() {
            assert_eq!(current.get(k), Some(v), "{k} {:?}", call["args"]);
        }
        assert_eq!(doc, current);
        t.projections(call);
    } else {
        assert!(
            raw == fs::read(&t.path).unwrap(),
            "state rewritten on rejection or replay"
        );
    }
}

fn replay(name: &str, n: usize) {
    let t = setup(name);
    assert_eq!(t.calls.len(), n);
    for call in &t.calls {
        prepare(&t, call);
        check(&t, call);
        let product = if name == "main_drift" {
            "drift"
        } else {
            "unsaved user edits"
        };
        assert_eq!(
            fs::read_to_string(t.s.main.join("product")).unwrap(),
            product
        );
        assert_eq!(
            fs::read_to_string(t.s.main.join(".gitignore")).unwrap(),
            ".agents/\n"
        );
        assert_eq!(fs::read_dir(&t.s.main).unwrap().count(), 3);
    }
}
#[test]
fn budget() {
    replay("budget", 2);
}
#[test]
fn contract() {
    replay("contract", 4);
}
#[test]
fn fix_ci() {
    replay("fix_ci", 3);
}
#[test]
fn gate_invalidation() {
    replay("gate_invalidation", 6);
}
#[test]
fn journal() {
    replay("journal", 10);
}
#[test]
fn main_drift() {
    replay("main_drift", 2);
}
#[test]
fn major_needs_spec_reviewer() {
    replay("major_needs_spec_reviewer", 12);
}
#[test]
fn operator() {
    replay("operator", 9);
}
#[test]
fn review() {
    replay("review", 8);
}
#[test]
fn scope_and_invalidations() {
    replay("scope_and_invalidations", 4);
}
#[test]
fn shadow() {
    replay("shadow", 8);
}
#[test]
fn shadow_limits() {
    replay("shadow_limits", 8);
}
#[test]
fn shadow_spec() {
    replay("shadow_spec", 7);
}
#[test]
fn spec() {
    replay("spec", 3);
}

fn response(output: Output, code: i32) -> Value {
    assert_eq!(output.status.code(), Some(code), "{output:?}");
    serde_json::from_slice(if code == 0 {
        &output.stdout
    } else {
        &output.stderr
    })
    .unwrap()
}

fn stable_error(t: &Run, call: &Value, reason: &str) {
    let before = fs::read(&t.path).unwrap();
    let err = response(command(t, call).output().unwrap(), 1);
    assert_eq!(err["reason"], reason);
    assert!(before == fs::read(&t.path).unwrap());
}

#[test]
fn corrupt() {
    let t = setup("scope_and_invalidations");
    let mut broken = load(&t.path);
    broken["journal"][0]["request"] = json!("changed");
    fs::write(&t.path, broken.to_string()).unwrap();
    stable_error(&t, &t.calls[1], "state_checksum_mismatch");
}

#[test]
fn invalid_journal() {
    let t = setup("scope_and_invalidations");
    check(&t, &t.calls[1]);
    let valid = state(&t.path);
    let request =
        json!({"args":["event","tests","--flow",valid["flow_id"],"--rev","1","--id","1"]});
    for (field, v) in [
        ("revision", json!(7)),
        ("event_id", json!("init")),
        ("step", json!("red")),
        ("next_step", json!("review")),
    ] {
        let mut invalid = valid.clone();
        invalid["journal"][1][field] = v;
        persist(&t.path, &invalid);
        stable_error(&t, &request, "invalid_journal");
    }
}

#[test]
fn duplicate_after_change() {
    let t = setup("scope_and_invalidations");
    let first = &t.calls[1];
    check(&t, first);
    fs::remove_file(&t.metric).unwrap();
    fs::remove_file(t.s.data.join("progress.json")).unwrap();
    fs::write(t.s.wt.join("outside"), "pending").unwrap();
    let before = fs::read(&t.path).unwrap();
    assert_eq!(
        response(command(&t, first).output().unwrap(), 0)["duplicate"],
        true
    );
    assert!(before == fs::read(&t.path).unwrap());
    t.projections(first);
    let args =
        json!({"args":["event","tests","--flow",state(&t.path)["flow_id"],"--rev","1","--id","1"]});
    stable_error(&t, &args, "outside_scope:outside");
}

fn compete(same_id: bool) {
    let t = setup("scope_and_invalidations");
    let mut a = t.calls[1].clone();
    a["args"][7] = json!("one");
    let mut b = a.clone();
    if !same_id {
        b["args"][7] = json!("two");
    }
    let child = command(&t, &a)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let second = command(&t, &b).output().unwrap();
    let first = child.wait_with_output().unwrap();
    let journal = &state(&t.path)["journal"];
    assert_eq!(journal.as_array().unwrap().len(), 2);
    assert_eq!(journal[0]["event_id"], "init");
    assert_eq!(journal[1]["revision"], 1);
    if same_id {
        let answers = [response(first, 0), response(second, 0)];
        assert_eq!(answers.iter().filter(|v| v["duplicate"] == true).count(), 1);
        assert_eq!(journal[1]["event_id"], "one");
    } else {
        let (win, lose, id) = if first.status.success() {
            (first, second, "one")
        } else {
            (second, first, "two")
        };
        assert_eq!(response(win, 0)["step"], "tests");
        assert_eq!(response(lose, 1)["reason"], "stale_revision");
        assert_eq!(journal[1]["event_id"], id);
    }
    t.projections(&a);
}
#[test]
fn race() {
    compete(true)
}
#[test]
fn concurrent_revisions() {
    compete(false)
}

#[test]
fn review_merge() {
    let t = setup("spec");
    let mut doc = state(&t.path);
    doc["gates"]["gate_a"] = json!("approved");
    doc["approvals"]["gate_a"] = json!({"flow_id":doc["flow_id"],"spec_hash":doc["spec_hash"]});
    doc["step"] = json!("review");
    doc["journal"][0]["next_step"] = json!("review");
    doc["last_checks"] =
        json!({"test":{"exit":0,"reason":"passed","log":".agents/deliver/test.log"}});
    persist(&t.path, &doc);
    let mut case: Value =
        serde_json::from_str(include_str!("../fixtures/events/merge.json")).unwrap();
    let reports = t.s.data.join("reports");
    fs::create_dir_all(&reports).unwrap();
    for (name, doc) in case["reports"].as_object().unwrap() {
        fs::write(reports.join(name), doc.to_string()).unwrap();
    }
    let result = response(command(&t, &case).output().unwrap(), 0);
    // Expand the same trusted plugin root used for the other recorded views.
    let exe = Path::new(env!("CARGO_BIN_EXE_deliver-engine"))
        .canonicalize()
        .unwrap();
    let plugin = exe
        .ancestors()
        .find(|p| p.ends_with("engine-rs"))
        .and_then(Path::parent)
        .unwrap_or(Path::new(""));
    let path = &mut case["view"]["instructions"]["path"];
    *path = json!(plugin.join(path.as_str().unwrap().strip_prefix("$PLUGIN/").unwrap()));
    assert_eq!(result, case["view"]);
    let mut merged = load(&reports.join("merged-0.json"));
    let mut proof = state(&t.path)["journal"][1]["evidence"].clone();
    assert_eq!(
        proof
            .as_object_mut()
            .unwrap()
            .remove("reports_hash")
            .unwrap(),
        digest(&json!([merged]))
    );
    assert_eq!(proof, case["proof"]);
    let stamp = merged
        .as_object_mut()
        .unwrap()
        .remove("created_at")
        .unwrap();
    chrono::DateTime::parse_from_rfc3339(stamp.as_str().unwrap()).unwrap();
    assert_eq!(merged, case["merged"]);
}

#[test]
fn review_revalidates_after_stop() {
    let t = setup("review");
    for call in &t.calls[..3] {
        prepare(&t, call);
        check(&t, call);
    }
    let accepted = &t.calls[4];
    let (name, bytes) = accepted["edits"]
        .as_object()
        .unwrap()
        .iter()
        .next()
        .unwrap();
    let path = t.s.wt.join(name);
    let valid = bytes.as_str().unwrap();
    let report: Value = serde_json::from_str(valid).unwrap();
    let stop = |active: bool, code: i32| {
        let event = json!({"agent_type":report["reviewer"],"cwd":t.s.wt,"last_assistant_message":name,"stop_hook_active":active});
        let mut child =
            t.s.command(&["subagent-stop"])
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .stderr(Stdio::piped())
                .spawn()
                .unwrap();
        child
            .stdin
            .take()
            .unwrap()
            .write_all(event.to_string().as_bytes())
            .unwrap();
        let out = child.wait_with_output().unwrap();
        assert_eq!(out.status.code(), Some(code), "{out:?}");
        out.stdout
    };
    prepare(&t, accepted);
    stop(false, 0);
    let altered = |key: &str, v: Value| {
        let mut bad = report.clone();
        bad[key] = v;
        bad.to_string()
    };
    for bad in [
        "{".to_owned(),
        altered("verdict", json!("OBJECTIONS")),
        altered("issues", json!([{"id":"incomplete"}])),
    ] {
        fs::write(&path, bad).unwrap();
        stop(false, 2);
        let last: Value = serde_json::from_slice(&stop(true, 0)).unwrap();
        assert_eq!(last["continue"], false);
        check(&t, &t.calls[2]);
    }
    fs::write(&path, format!("{{\"issues\":[false],{}", &valid[1..])).unwrap();
    stop(false, 2);
    check(&t, &t.calls[2]);
    fs::write(&path, altered("snapshot", json!("0".repeat(64)))).unwrap();
    assert!(stop(true, 0).is_empty());
    check(&t, &t.calls[3]);
    prepare(&t, accepted);
    check(&t, accepted);
}
