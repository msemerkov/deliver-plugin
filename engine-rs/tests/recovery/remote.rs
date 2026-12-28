#[path = "../common/inventory.rs"]
mod snapshot;
// Reuse the published CI state and recorded forge transport for recovery.
use super::*;

fn replay(name: &str, n: usize) {
    let s = checkout();
    let mut state = fixture(&s, include_str!("../fixtures/ci/flow.json"))["base"].take();
    let data = fixture(&s, include_str!("../fixtures/recovery/remote.json"));
    let calls = data["cases"][name].as_array().unwrap();
    assert_eq!(calls.len(), n);
    for call in calls {
        check(&s, &data["rows"], &mut state, call);
        if let Some(text) = call["product"].as_str() {
            assert_eq!(fs::read_to_string(s.wt.join("product")).unwrap(), text);
        }
    }
}

macro_rules! resume {
    ($name:ident,$n:literal) => {
        #[test]
        fn $name() {
            replay(stringify!($name), $n);
        }
    };
}
resume!(test_ci_rebind, 3);
resume!(test_paused_no_observation, 1);
resume!(test_pending_decision, 1);
resume!(test_bad_head, 1);
resume!(test_corrective_work, 3);
resume!(test_restore_approval, 2);
resume!(test_gitlab_no_automatic_poll, 1);
resume!(test_no_history, 2);

mod batch {
    use super::*;
    use std::{
        fs::File,
        os::unix::{fs::symlink, io::AsRawFd},
        path::PathBuf,
    };
    fn persist(path: &Path, state: &Value) {
        let mut doc = state.clone();
        doc["checksum"] = json!(digest(state));
        fs::write(path, doc.to_string()).unwrap();
    }
    fn add(s: &Sandbox, name: &str) -> PathBuf {
        let root = s.root.join(name);
        s.git(&[
            "worktree",
            "add",
            "-q",
            "-b",
            &format!("feature/{name}"),
            root.to_str().unwrap(),
            "main",
        ]);
        // The published snapshot binds file modes in each linked checkout.
        for file in [".gitignore", "product"] {
            fs::set_permissions(root.join(file), fs::Permissions::from_mode(0o644)).unwrap();
        }
        let data = root.join(".agents/deliver");
        fs::create_dir_all(&data).unwrap();
        data
    }
    fn prepare(s: &Sandbox, call: &Value, data: &Value) -> Option<File> {
        let mut busy = None;
        for n in call["extra"].as_array().unwrap() {
            let name = n.as_str().unwrap();
            let dir = add(s, name);
            persist(&dir.join("state.json"), &data["extra"][name]);
            let lock = dir.join("engine.lock");
            match name {
                "missing" => continue,
                "unsafe" => {
                    symlink(s.data.join("engine.lock"), lock).unwrap();
                    continue;
                }
                "next" => {
                    let plan = dir.join("plan.md");
                    fs::write(&plan, "approved").unwrap();
                    fs::set_permissions(plan, fs::Permissions::from_mode(0o644)).unwrap();
                }
                _ => {}
            }
            let file = File::create(lock).unwrap();
            if name == "busy" {
                // SAFETY: this test keeps the file descriptor alive during reconciliation.
                assert_eq!(
                    unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) },
                    0
                );
                busy = Some(file);
            }
        }
        if call["extra"]
            .as_array()
            .unwrap()
            .iter()
            .any(|name| name == "broken")
        {
            let bad = add(s, "bad");
            let link = add(s, "link");
            for dir in [&bad, &link] {
                File::create(dir.join("engine.lock")).unwrap();
            }
            fs::write(bad.join("state.json"), "{").unwrap();
            symlink(s.data.join("state.json"), link.join("state.json")).unwrap();
        }
        busy
    }
    fn run(name: &str, n: usize) {
        let s = checkout();
        let mut state = fixture(&s, include_str!("../fixtures/ci/flow.json"))["base"].take();
        let data = fixture(&s, include_str!("../fixtures/recovery/remote.json"));
        let calls = data["cases"][name].as_array().unwrap();
        assert_eq!(calls.len(), n);
        persist(&s.data.join("state.json"), &state);
        let mut busy = None;
        for call in calls {
            if call["cmd"][0] != "reconcile" {
                check(&s, &data["rows"], &mut state, call);
                continue;
            }
            if let Some(setup) = call.get("setup") {
                apply(&mut state, setup);
                persist(&s.data.join("state.json"), &state);
            }
            if call.get("extra").is_some() {
                busy = prepare(&s, call, &data);
            }
            let mut paths = BTreeMap::new();
            for dir in fs::read_dir(&s.root).unwrap() {
                let dir = dir.unwrap();
                let p = dir.path().join(".agents/deliver/state.json");
                if p.is_file() && !p.is_symlink() {
                    paths.insert(
                        dir.file_name().into_string().unwrap(),
                        (p.clone(), fs::read(p).unwrap()),
                    );
                }
            }
            let dry = call["cmd"][2] == "--dry-run";
            forge(&s, &data["rows"], call);
            let trees = || {
                let mut tree = snapshot::inventory(&s.root);
                // Only the simulated forge advances its queue in dry-run.
                tree.remove(&s.root.join("index"));
                tree
            };
            let before = dry.then(trees);
            let mut cmd = s.command(&["reconcile", "--all"]);
            if dry {
                cmd.arg("--dry-run");
            }
            let cwd = if name == "test_mixed" {
                s.root.join("busy")
            } else {
                s.main.clone()
            };
            cmd.current_dir(cwd).env(
                "DELIVER_SESSION_ID",
                if name == "test_invalid_approval_record" {
                    "primary"
                } else {
                    "do-not-bind"
                },
            );
            let out = crate::test_bounded::output(&mut cmd, 25);
            assert!(out.stderr.is_empty(), "{out:?}");
            assert_eq!(
                out.status.code().unwrap(),
                call["exit"].as_i64().unwrap() as i32,
                "{out:?}"
            );
            let result: Value = serde_json::from_slice(&out.stdout).unwrap();
            assert_eq!(result, call["result"]);
            assert!(!s.root.join("error").exists());
            assert_eq!(
                read(&s.root.join("index")),
                call["tape"].as_array().unwrap().len()
            );
            if let Some(old) = before {
                assert_eq!(trees(), old);
            }
            for (key, (p, raw)) in paths {
                if let Some(effect) = call["effects"].get(&key) {
                    let mut expected: Value = serde_json::from_slice(&raw).unwrap();
                    expected.as_object_mut().unwrap().remove("checksum");
                    let owner = expected["session_id"].clone();
                    apply(&mut expected, effect);
                    let mut current = read(&p);
                    let checksum = current.as_object_mut().unwrap().remove("checksum").unwrap();
                    assert_eq!(checksum, digest(&current));
                    assert_eq!(current["session_id"], owner);
                    let last = current["journal"]
                        .as_array_mut()
                        .unwrap()
                        .last_mut()
                        .unwrap();
                    let at = last.as_object_mut().unwrap().remove("at").unwrap();
                    DateTime::parse_from_rfc3339(at.as_str().unwrap()).unwrap();
                    assert_eq!(current, expected);
                    assert_eq!(
                        read(&p.with_file_name("progress.json")),
                        call["progress"][&key]
                    );
                } else {
                    assert!(fs::read(p).unwrap() == raw, "unexpected write to {key}");
                }
            }
        }
        drop(busy);
        assert_eq!(
            fs::read(s.main.join("product")).unwrap(),
            b"unsaved user edits"
        );
        assert_eq!(fs::read(s.main.join(".gitignore")).unwrap(), b".agents/\n");
        assert_eq!(fs::read_dir(&s.main).unwrap().count(), 3);
    }
    #[test]
    fn test_dry_apply_repeat() {
        run("test_dry_apply_repeat", 3)
    }
    #[test]
    fn test_mixed() {
        run("test_mixed", 1)
    }
    #[test]
    fn test_invalid_approval_record() {
        run("test_invalid_approval_record", 2)
    }
    #[test]
    fn test_multiple_publications() {
        run("test_multiple_publications", 1)
    }
    #[test]
    fn test_dry_run_no_files() {
        run("test_dry_run_no_files", 1)
    }
    #[test]
    fn test_shadow() {
        let s = checkout();
        let state = fixture(&s, include_str!("../fixtures/ci/flow.json"))["base"].take();
        persist(&s.data.join("state.json"), &state);
        let before = snapshot::inventory(&s.root);
        let out = crate::test_bounded::output(
            s.command(&["--shadow", "reconcile", "--all"])
                .current_dir(&s.main),
            10,
        );
        assert_eq!(out.status.code(), Some(1));
        assert_eq!(
            serde_json::from_slice::<Value>(&out.stderr).unwrap()["reason"],
            "shadow_reconciliation_forbidden"
        );
        assert_eq!(snapshot::inventory(&s.root), before);
    }
}
