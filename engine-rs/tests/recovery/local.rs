//! Reuse the read scenarios with the additional full resume comparison of
//! recovery_contract.Budget. Responses and changes are from deliver--v2.8.0.
use super::*;

fn reference(name: &str) -> Value {
    let root = Path::new(env!("CARGO_BIN_EXE_deliver-engine"))
        .canonicalize()
        .unwrap();
    let plugin = root
        .ancestors()
        .find(|p| p.ends_with("engine-rs"))
        .and_then(Path::parent)
        .unwrap_or(Path::new(""));
    let mut doc: Value =
        serde_json::from_str(include_str!("../fixtures/recovery/local.json")).unwrap();
    let mut item = doc[name].take();
    let expand = |v: &mut Value| {
        let relative = v["instructions"]["path"]
            .as_str()
            .unwrap()
            .strip_prefix("$PLUGIN/")
            .unwrap();
        v["instructions"]["path"] = json!(plugin.join(relative));
    };
    if name == "test_shadow" {
        expand(&mut item[0]);
    } else if name != "test_projections" {
        for pair in item.as_array_mut().unwrap() {
            expand(&mut pair[0]);
        }
    }
    item
}
fn update(mut state: Value, delta: &Value) -> Value {
    let fields = state.as_object_mut().unwrap();
    fields.remove("checksum");
    fields.extend(delta.as_object().unwrap().clone());
    state["checksum"] = json!(hash(&state));
    state
}

fn adjust_sample(b: &Budget, sample: &mut Value) {
    // Response fingerprints bind the timestamp of each individual rollout.
    let manifest: Value = serde_json::from_slice(&fs::read(b.manifest()).unwrap()).unwrap();
    sample["measured_at"] = manifest["measured_at"].clone();
    for sid in manifest["turns"].as_object().unwrap().keys() {
        for (suffix, actor) in [
            ("", "main"),
            ("-worker", "subagent_other"),
            ("-guardian", "auto_review"),
        ] {
            let tid = format!("{sid}{suffix}");
            let record: Value = serde_json::from_str(
                fs::read_to_string(b.s.root.join(&tid))
                    .unwrap()
                    .lines()
                    .nth(1)
                    .unwrap(),
            )
            .unwrap();
            let usage = json!({"calls":1,"input_tokens":8,"cached_input_tokens":6,"uncached_input_tokens":2,"output_tokens":2,"total_tokens":10});
            let key = format!("{:x}", Sha256::digest(tid.as_bytes()));
            let row = &mut sample["responses"][key];
            assert!(row["record"].is_string());
            row["record"] = json!(hash(&json!([
                record["timestamp"],
                sid,
                "turn",
                tid,
                actor,
                "no_tool",
                usage
            ])));
        }
    }
}
fn compare(name: &str, n: usize, scenario: impl FnOnce(&mut dyn FnMut(&Budget) -> Value)) {
    let mut tape = reference(name);
    assert_eq!(tape.as_array().unwrap().len(), n);
    let mut i = 0;
    scenario(&mut |b| {
        let before = b.state();
        let mut answer = tape[i][0].take();
        let mut delta = tape[i][1].take();
        i += 1;
        if let Some(sample) = delta.get_mut("budget_sample") {
            adjust_sample(b, sample);
        }
        let state = update(before, &delta);
        answer["flow_id"] = json!(b.flow());
        answer["diff_base"] = state["diff_base"].clone();
        answer["plugin_version"] = json!(env!("CARGO_PKG_VERSION"));
        answer["task_budget"]["measured_at"] = state["budget_sample"]["measured_at"].clone();
        let start = DateTime::parse_from_rfc3339(state["journal"][0]["at"].as_str().unwrap())
            .unwrap()
            .timestamp();
        let earliest = now().timestamp() - start;
        let mut actual = b.cmd(&["resume"]);
        let seconds = actual["task_budget"]["used"]
            .as_object_mut()
            .unwrap()
            .remove("seconds")
            .unwrap();
        assert!(((earliest - 1).max(0)..=now().timestamp() - start + 1)
            .contains(&seconds.as_i64().unwrap()));
        answer["task_budget"]["used"]
            .as_object_mut()
            .unwrap()
            .remove("seconds")
            .unwrap();
        assert_eq!(actual, answer, "{name} resume {i}");
        assert_eq!(b.state(), state, "{name} state {i}");
        actual
    });
    assert_eq!(i, n);
}
#[test]
fn test_rebind() {
    compare("test_rebind", 2, |resume| rebind(resume))
}
#[test]
fn test_main() {
    compare("test_main", 1, |resume| before_review(resume))
}
#[test]
fn test_missing() {
    compare("test_missing", 4, |resume| missing(resume))
}

fn start(shadow: bool) -> Sandbox {
    let s = Sandbox::new();
    fs::write(
        s.data.join("config.json"),
        json!({"product":["product"],"tests":["test.py"],"test":["true"]}).to_string(),
    )
    .unwrap();
    let mut args = INIT.to_vec();
    if shadow {
        args.insert(0, "--shadow");
    }
    let mut cmd = s.command(&args);
    cmd.env_remove("DELIVER_SESSION_ID");
    invoke(cmd, None);
    s
}
fn load(path: &Path) -> Value {
    serde_json::from_slice(&fs::read(path).unwrap()).unwrap()
}
#[test]
fn test_shadow() {
    let s = start(true);
    let path = s.data.join("shadow.json");
    let state = load(&path);
    let mut expected = reference("test_shadow");
    expected[0]["flow_id"] = state["flow_id"].clone();
    let mut cmd = s.command(&["--shadow", "resume", "--compact"]);
    cmd.env_remove("DELIVER_SESSION_ID")
        .env("CODEX_SESSION_ID", "new");
    assert_eq!(invoke(cmd, None), expected[0]);
    assert_eq!(load(&path), update(state, &expected[1]));
    assert!(!s.data.join("state.json").exists());
    assert!(!s.data.join("progress.json").exists());
}
#[test]
fn test_projections() {
    let s = start(false);
    let path = s.data.join("state.json");
    let before = fs::read(&path).unwrap();
    let state = load(&path);
    let progress = s.data.join("progress.json");
    let metric = fs::read_dir(s.main.join(".git/deliver-metrics"))
        .unwrap()
        .map(|x| x.unwrap().path())
        .find(|f| f.extension().is_some_and(|x| x == "json"))
        .unwrap();
    fs::remove_file(&progress).unwrap();
    fs::remove_file(&metric).unwrap();
    let mut cmd = s.command(&["resume"]);
    cmd.env_remove("DELIVER_SESSION_ID");
    invoke(cmd, None);
    assert_eq!(fs::read(&path).unwrap(), before);
    let mut expected = reference("test_projections");
    let at = DateTime::parse_from_rfc3339(state["journal"][0]["at"].as_str().unwrap()).unwrap();
    let iso = at.to_rfc3339_opts(
        if at.timestamp_subsec_micros() == 0 {
            SecondsFormat::Secs
        } else {
            SecondsFormat::Micros
        },
        false,
    );
    expected[1]["plugin_version"] = json!(env!("CARGO_PKG_VERSION"));
    for key in ["started", "updated"] {
        expected[1][key] = json!(iso);
    }
    assert_eq!(load(&progress), expected[0]);
    assert_eq!(load(&metric), expected[1]);
    assert_eq!(
        fs::read(s.main.join("product")).unwrap(),
        b"unsaved user edits"
    );
    assert_eq!(fs::read(s.main.join(".gitignore")).unwrap(), b".agents/\n");
    assert_eq!(fs::read_dir(&s.main).unwrap().count(), 3);
}
#[test]
fn test_main_drift() {
    let s = start(false);
    let path = s.data.join("state.json");
    let before = fs::read(&path).unwrap();
    fs::write(s.main.join("product"), "operator change").unwrap();
    let mut cmd = s.command(&["resume"]);
    cmd.env_remove("DELIVER_SESSION_ID")
        .env("CODEX_THREAD_ID", "new");
    let response = invoke(cmd, Some("main_checkout_changed"));
    assert_eq!(response["reason"], "main_checkout_changed:product");
    assert_eq!(fs::read(path).unwrap(), before);
}
