//! Read-only projections of Python 2.8 major routes. The original differential
//! tests ran every transition on the oracle, including its legacy script adapter.
//! Replay those recorded states as data. Never execute commands in the fixtures.
mod common;
#[path = "common/hash.rs"]
mod hash;
#[path = "common/inventory.rs"]
mod snapshot;

use common::Sandbox;
use serde_json::{json, Value};
use std::{
    fs,
    os::unix::fs::PermissionsExt,
    path::{Component, Path},
};

const SPEC: &str = include_str!("fixtures/routes/spec.json");
const PROTOTYPE: &str = include_str!("fixtures/routes/prototype_first.json");
const CONTRACT: &str = include_str!("fixtures/routes/contract_first.json");

#[derive(PartialEq, Eq, Clone, Copy)]
enum Suite {
    Routes,
    Major,
}

fn restore(s: &Sandbox, state: &mut Value, frame: &Value) {
    for (name, data) in frame["files"].as_object().unwrap() {
        let file = Path::new(name);
        assert!(file.components().all(|c| matches!(c, Component::Normal(_))));
        assert!(
            file.starts_with(".agents/deliver")
                || matches!(
                    name.as_str(),
                    ".gitignore" | "product" | "contract.txt" | "test.py"
                )
        );
        let path = s.wt.join(file);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(&path, data.as_str().unwrap()).unwrap();
        fs::set_permissions(path, fs::Permissions::from_mode(0o644)).unwrap();
    }
    let changes = frame["state"].as_object().unwrap();
    let append = frame["journal"].as_array().unwrap();
    if changes.is_empty() && append.is_empty() {
        return;
    }
    state.as_object_mut().unwrap().extend(changes.clone());
    state["main"] = json!(s.main);
    state["worktree"] = json!(s.wt);
    state["journal"]
        .as_array_mut()
        .unwrap()
        .extend_from_slice(append);
    let mut doc = state.clone();
    doc["checksum"] = json!(hash::digest(state));
    fs::write(s.data.join("state.json"), doc.to_string()).unwrap();
}

fn check(s: &Sandbox, command: &str, mut expected: Value) {
    let mut args = command.split_whitespace().collect::<Vec<_>>();
    if command == "preflight" || command == "next" {
        let exe = Path::new(env!("CARGO_BIN_EXE_deliver-engine"))
            .canonicalize()
            .unwrap();
        let plugin = if command == "next" {
            let root = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
            args.extend(["--plugin-root", root.to_str().unwrap()]);
            root
        } else {
            exe.ancestors()
                .find(|p| p.ends_with("engine-rs"))
                .and_then(Path::parent)
                .unwrap_or(Path::new(""))
        };
        let path = &mut expected["instructions"]["path"];
        let relative = path.as_str().unwrap().strip_prefix("$PLUGIN/").unwrap();
        *path = json!(plugin.join(relative));
    }
    let before = snapshot::inventory(&s.root);
    let out = s.command(&args).output().unwrap();
    assert!(
        out.status.success() && out.stderr.is_empty(),
        "{command}: {out:?}"
    );
    assert_eq!(snapshot::inventory(&s.root), before, "{command}");
    let result: Value = serde_json::from_slice(&out.stdout).unwrap();
    assert_eq!(result, expected, "{command}");
}

fn replay(route: &str, tape: &str, suite: Suite) {
    let s = Sandbox::new();
    let frames: Vec<Value> = serde_json::from_str(tape).unwrap();
    let mut state = json!({"journal":[]});
    let head = s.git(&["rev-parse", "HEAD"]);
    let mut counts = [0; 10];
    for frame in frames {
        restore(&s, &mut state, &frame);
        // Force a stale stat cache for a tracked path with unchanged bytes.
        // A read-only next must not rewrite the linked worktree's index.
        fs::File::open(s.wt.join(".gitignore"))
            .unwrap()
            .set_modified(std::time::UNIX_EPOCH + std::time::Duration::from_secs(123456789))
            .unwrap();
        assert_eq!(state["diff_base"], head);
        assert_eq!(state["route"], route);
        for (command, expected) in frame["checks"].as_object().unwrap() {
            let (owner, index) = match command.as_str() {
                "validate-state" => (Suite::Major, 0),
                "snapshot" => (Suite::Major, 1),
                "snapshot --inspect" => (Suite::Major, 2),
                "next" => (Suite::Major, 3),
                "git-check" => (Suite::Routes, 4),
                "evidence" => (Suite::Routes, 5),
                "preflight" => (Suite::Routes, 6),
                "status --compact" => (Suite::Routes, 7),
                "matrix" => (Suite::Routes, 8),
                "matrix --template" => (Suite::Routes, 9),
                _ => panic!("unrecognized reader {command}"),
            };
            counts[index] += 1;
            if owner == suite {
                check(&s, command, expected.clone());
            }
        }
    }
    assert_eq!(state["step"], "publish");
    // A missing projection must not silently reduce the scope of the replay.
    let expected = match route {
        "spec" => [9, 9, 9, 9, 9, 4, 3, 3, 0, 0],
        "prototype-first" => [11, 11, 11, 11, 11, 4, 3, 3, 0, 0],
        "contract-first" => [11, 11, 11, 14, 11, 4, 3, 3, 2, 1],
        _ => panic!("unexpected route"),
    };
    assert_eq!(counts, expected);
    assert_eq!(
        fs::read(s.main.join("product")).unwrap(),
        b"unsaved user edits"
    );
    assert_eq!(fs::read(s.main.join(".gitignore")).unwrap(), b".agents/\n");
    assert_eq!(fs::read_dir(&s.main).unwrap().count(), 3);
}

#[test]
fn routes_spec() {
    replay("spec", SPEC, Suite::Routes);
}
#[test]
fn routes_prototype_first() {
    replay("prototype-first", PROTOTYPE, Suite::Routes);
}
#[test]
fn routes_contract_first() {
    replay("contract-first", CONTRACT, Suite::Routes);
}
#[test]
fn major_spec() {
    replay("spec", SPEC, Suite::Major);
}
#[test]
fn major_prototype_first() {
    replay("prototype-first", PROTOTYPE, Suite::Major);
}
#[test]
fn major_contract_first() {
    replay("contract-first", CONTRACT, Suite::Major);
}
