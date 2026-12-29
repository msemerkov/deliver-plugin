use super::{
    flow::{doc, read, Flow},
    hash,
};
use serde_json::{json, Value};
use std::{fs, path::Path};
fn inventory(root: &Path, dir: &Path, result: &mut Value) {
    if !dir.exists() {
        return;
    }
    for entry in fs::read_dir(dir).unwrap() {
        let path = entry.unwrap().path();
        assert!(!path.is_symlink());
        if path.is_dir() {
            inventory(root, &path, result);
        } else {
            let key = path.strip_prefix(root).unwrap().to_str().unwrap();
            result[key] = if key.ends_with(".json") {
                doc(&path)
            } else {
                json!(read(&path))
            };
        }
    }
}

pub(super) fn replay(tape: &str, config_digest: &str, count: usize, details: &[&str]) -> Flow {
    let mut f = Flow::new();
    f.oracle_modes = true;
    let mut record: Value = serde_json::from_str(tape).unwrap();
    assert_eq!(record["events"].as_array().unwrap().len(), count);
    let mut expected = record["initial"].take();
    // Only the recorded, reviewed POSIX check commands may execute.
    assert_eq!(hash::digest(&expected["config"]), config_digest);
    for item in expected["local_checks"].as_array().unwrap() {
        assert_eq!(
            item["argv"],
            expected["config"][item["id"].as_str().unwrap()]
        );
    }
    expected["main"] = json!(f.s.main);
    expected["worktree"] = json!(f.s.wt);
    f.write("plan.md", "approved");
    f.persist(expected.clone());
    let engine = Path::new(env!("CARGO_BIN_EXE_deliver-engine"))
        .canonicalize()
        .unwrap();
    let plugin = engine
        .ancestors()
        .find(|p| p.ends_with("engine-rs"))
        .and_then(Path::parent)
        .unwrap_or(Path::new(""));
    // Retain the original 2.8 recordings. Add only the expected 3.1.1
    // diagnostic to the reply and the matching attempt file in later views.
    let mut details = details.iter();
    let mut rejected = std::collections::BTreeMap::new();
    for event in record["events"].as_array_mut().unwrap() {
        for (name, data) in event["edits"].as_object().unwrap() {
            assert!(matches!(
                name.as_str(),
                "test.py"
                    | "product"
                    | ".agents/deliver/code"
                    | ".agents/deliver/fixture"
                    | ".agents/deliver/new"
                    | ".agents/deliver/drop"
            ));
            if let Some(text) = data.as_str() {
                f.put(name, text)
            } else {
                fs::remove_file(f.s.wt.join(name)).unwrap();
            }
        }
        let folder =
            f.s.data
                .join("checks")
                .join(expected["flow_id"].as_str().unwrap())
                .join(expected["revision"].to_string());
        let before = read(&f.state);
        let mut view = event["view"].take();
        if view["diagnostic"]["reason"] == "expected_failure_missing" {
            let code = details.next().expect("expected RED detail");
            view["diagnostic"]["detail"] = json!(code);
            let log = Path::new(view["log"].as_str().unwrap()).with_extension("json");
            rejected.insert(log, code);
        }
        for (name, file) in event["files"].as_object_mut().unwrap() {
            if let Some(code) = rejected.get(folder.join(name).strip_prefix(&f.s.wt).unwrap()) {
                file["detail"] = json!(code);
            }
        }
        if let Some(path) = view["instructions"]["path"].as_str() {
            view["instructions"]["path"] =
                json!(plugin.join(path.strip_prefix("$PLUGIN/").unwrap()));
        }
        let args: Vec<_> = event["args"]
            .as_array()
            .unwrap()
            .iter()
            .map(|a| a.as_str().unwrap())
            .collect();
        assert!(matches!(
            args.as_slice(),
            ["run", ..]
                | ["--compact", "run", ..]
                | ["event", "green", ..]
                | [
                    "--compact",
                    "event",
                    "green" | "red" | "tests" | "implement" | "invalidate",
                    ..
                ]
        ));
        let error = if event["code"] == 1 {
            Some(view["reason"].as_str().unwrap())
        } else {
            None
        };
        let result = f.call(&args, error);
        assert_eq!(result, view, "{args:?}");
        let actual = f.load();
        if event["changes"] == json!({}) {
            assert_eq!(before, read(&f.state));
        }
        for key in event["removed"].as_array().unwrap() {
            expected
                .as_object_mut()
                .unwrap()
                .remove(key.as_str().unwrap())
                .unwrap();
        }
        for (k, v) in event["changes"].as_object().unwrap() {
            if k == "journal" {
                assert_eq!(v.as_array().unwrap().len(), 1);
                let mut row = v[0].clone();
                let at = actual["journal"].as_array().unwrap().last().unwrap()["at"].clone();
                chrono::DateTime::parse_from_rfc3339(at.as_str().unwrap()).unwrap();
                row["at"] = at;
                expected[k].as_array_mut().unwrap().push(row);
            } else {
                expected[k] = v.clone();
            }
        }
        assert_eq!(actual, expected, "{args:?}");
        if args[0] == "--compact"
            && error.is_none()
            && matches!(
                actual["journal"].as_array().unwrap().last().unwrap()["type"].as_str(),
                Some("red" | "green")
            )
        {
            let original = read(&f.state);
            assert_eq!(f.cmd(&args)["duplicate"], true);
            assert_eq!(original, read(&f.state));
        }
        let mut files = json!({});
        inventory(&folder, &folder, &mut files);
        assert_eq!(files, event["files"], "{args:?}");
        f.s.assert_main_intact();
    }
    assert_eq!(details.next(), None);
    if expected["config"]["test"][2] == "echo check >> .agents/deliver/count" {
        assert_eq!(read(f.s.data.join("count")), "check\n");
    }
    f
}
