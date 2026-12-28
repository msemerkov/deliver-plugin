//! Use the same state transitions as the read-only major route contracts.
use super::*;
use std::path::Component;

fn route(name: &str, frames: &str, count: usize) {
    let s = Sandbox::new();
    let rows = tape(&s, name, count);
    let mut state = json!({"journal":[]});
    let mut next = 0;
    for frame in serde_json::from_str::<Vec<Value>>(frames).unwrap() {
        for (file, text) in frame["files"].as_object().unwrap() {
            let rel = Path::new(file);
            assert!(rel.components().all(|c| matches!(c, Component::Normal(_))));
            assert!(
                rel.starts_with(".agents/deliver")
                    || matches!(
                        file.as_str(),
                        ".gitignore" | "product" | "contract.txt" | "test.py"
                    )
            );
            let path = s.wt.join(rel);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(&path, text.as_str().unwrap()).unwrap();
            fs::set_permissions(&path, fs::Permissions::from_mode(0o644)).unwrap();
        }
        let entries = frame["journal"].as_array().unwrap();
        if entries.is_empty() {
            continue;
        }
        state
            .as_object_mut()
            .unwrap()
            .extend(frame["state"].as_object().unwrap().clone());
        state["main"] = json!(s.main);
        state["worktree"] = json!(s.wt);
        state["journal"]
            .as_array_mut()
            .unwrap()
            .extend_from_slice(entries);
        persist(&s, &state);
        let mut check = |args: Value| {
            assert_eq!(rows[next]["args"], args);
            replay(&s, &rows, next);
            next += 1;
        };
        check(json!(["handoff"]));
        match state["step"].as_str().unwrap() {
            "implement" => check(json!(["handoff", "--role", "implementer"])),
            "tests" | "red" => check(json!(["handoff", "--role", "tester"])),
            _ => {}
        }
        if state["revision"] != 0 {
            check(json!(["--compact", "handoff"]))
        }
        let roles: &[&str] = match state["step"].as_str().unwrap() {
            "review" => &["deliver-correctness-reviewer", "deliver-code-reviewer"],
            "spec_review" => &["deliver-spec-linter", "deliver-spec-reviewer"],
            _ => &[],
        };
        for role in roles {
            check(json!(["handoff", "--role", role]))
        }
    }
    assert_eq!(next, count);
    assert_eq!(state["step"], "publish");
    assert_eq!(
        fs::read(s.main.join("product")).unwrap(),
        b"unsaved user edits"
    );
}
#[test]
fn spec() {
    route("spec", include_str!("../fixtures/routes/spec.json"), 23)
}
#[test]
fn contract_first() {
    route(
        "contract_first",
        include_str!("../fixtures/routes/contract_first.json"),
        27,
    )
}
#[test]
fn prototype_first() {
    route(
        "prototype_first",
        include_str!("../fixtures/routes/prototype_first.json"),
        27,
    )
}
