use super::*;

impl Case {
    pub(super) fn usage(&self) -> Value {
        let sample: Value =
            serde_json::from_str(include_str!("../fixtures/context/active.json")).unwrap();
        let mut manifest = sample["manifest"].clone();
        manifest["measured_at"] = now();
        manifest["flow_id"] = self.state()["flow_id"].clone();
        for name in ["root", "root-worker", "root-guardian"] {
            fs::write(
                self.s.root.join(name),
                sample["files"][name].as_str().unwrap(),
            )
            .unwrap()
        }
        for file in manifest["rollouts"].as_array_mut().unwrap() {
            *file = json!(self
                .s
                .root
                .join(file.as_str().unwrap().strip_prefix("$ROOT/").unwrap()))
        }
        fs::write(self.s.data.join("budget-usage.json"), manifest.to_string()).unwrap();
        manifest
    }
    fn increase(&self, name: &str) {
        let mut expected = self.state();
        let mut doc = fixture(name);
        if name == "metered_extend" {
            let sample = self.usage();
            for key in ["reply", "change"] {
                let field = if key == "reply" {
                    "task_budget"
                } else {
                    "budget_sample"
                };
                doc[key][field]["measured_at"] = sample["measured_at"].clone()
            }
        }
        let mut args = self.extend(doc["preview"].clone());
        if name == "compact" {
            args.push("--compact".into())
        }
        let p = self.prompt(&args);
        assert_eq!(p.preview, doc["preview"]);
        let fields: Vec<_> = [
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
        ]
        .iter()
        .map(|k| &expected[*k])
        .collect();
        let code = hash::digest(&json!(fields))[..6].to_uppercase();
        assert_eq!(
            p.challenge,
            format!("extend-budget {} {code}", doc["preview"])
        );
        let start = SystemTime::now();
        let reply = p.confirm(None);
        let actual = self.state();
        let event = actual["budget_extensions"]
            .as_array()
            .unwrap()
            .last()
            .unwrap();
        verify_time(&event["at"], start);
        let mut ext = doc["change"]
            .as_object_mut()
            .unwrap()
            .remove("budget_extensions")
            .unwrap();
        ext["at"] = event["at"].clone();
        if expected.get("budget_extensions").is_none() {
            expected["budget_extensions"] = json!([])
        }
        expected["budget_extensions"]
            .as_array_mut()
            .unwrap()
            .push(ext);
        expected
            .as_object_mut()
            .unwrap()
            .extend(doc["change"].as_object().unwrap().clone());
        assert_eq!(actual, expected);
        let elapsed = reply["task_budget"]["used"]["seconds"].as_i64().unwrap();
        let begun = time(&actual["journal"][0]["at"]);
        let upper = DateTime::<Utc>::from(SystemTime::now());
        assert!((0..=(upper - begun).num_seconds().max(0)).contains(&elapsed));
        doc["reply"]["task_budget"]["used"]["seconds"] = json!(elapsed);
        let exe = Path::new(env!("CARGO_BIN_EXE_deliver-engine"))
            .canonicalize()
            .unwrap();
        let plugin = exe
            .ancestors()
            .find(|p| p.ends_with("engine-rs"))
            .and_then(Path::parent)
            .unwrap_or(Path::new(""));
        let path = &mut doc["reply"]["instructions"]["path"];
        *path = json!(plugin.join(path.as_str().unwrap().strip_prefix("$PLUGIN/").unwrap()));
        assert_eq!(reply, doc["reply"]);
    }
}
#[test]
fn limits() {
    let c = Case::new("limits");
    let args = c.extend(json!({"tokens":150,"cost_usd":0.25}));
    write(&c.user, "unsaved user edits");
    c.wrong(&args, |s| s.replace("150", "151"), "confirmation_mismatch");
    c.increase("increase");
    c.denied(&args, "invalid_budget_increase");
    c.denied(&c.extend(json!({"tokens":140})), "invalid_budget_increase");
    c.increase("compact");
    assert_eq!(fs::read(c.user).unwrap(), b"unsaved user edits");
    assert_eq!(
        fs::read(c.s.main.join(".gitignore")).unwrap(),
        b".agents/\n"
    );
    assert_eq!(fs::read_dir(c.s.main.as_path()).unwrap().count(), 3);
}
#[test]
fn invalid_budget() {
    let c = Case::new("base");
    c.configure(json!({"tokens":100}), false);
    for limits in [
        json!({}),
        json!({"tokens":true}),
        json!({"tokens":101.5}),
        json!({"tokens":0}),
        json!({"other":1}),
    ] {
        c.denied(&c.extend(limits), "invalid_task_budget")
    }
    for limits in [
        json!({"seconds":180}),
        json!({"tokens":100}),
        json!({"tokens":99}),
    ] {
        c.denied(&c.extend(limits), "invalid_budget_increase")
    }
    let mut args = c.extend(json!({"tokens":120}));
    args[4] = "3".into();
    c.denied(&args, "stale_budget_request");
}
#[test]
fn gate_budget() {
    let c = Case::new("gate_budget");
    write(&c.user, "operator edit");
    c.denied(
        &c.main(),
        "task_budget_paused: inspect next, refresh usage, extend-budget or abort",
    );
    write(&c.user, "unsaved user edits");
    c.wrong(
        &c.extend(json!({"review_cycles":2})),
        |line| format!("approve {}", line.split_whitespace().last().unwrap()),
        "confirmation_mismatch",
    );
    c.increase("gate_extend");
    assert!(c.read("next")["expected"]
        .as_array()
        .unwrap()
        .contains(&json!("approve")));
}
#[test]
fn shadow() {
    let c = Case::new("shadow");
    c.increase("shadow_extend");
    for path in ["state.json", "progress.json"] {
        assert!(!c.s.data.join(path).exists())
    }
}
#[test]
fn metered_extension() {
    let c = Case::new("metered");
    write(&c.user, "unsaved user edits");
    c.increase("metered_extend");
    assert_eq!(c.state()["budget_sample"]["tokens"], 30);
}
#[test]
fn stale_budget_challenge() {
    let c = Case::new("base");
    c.configure(json!({"seconds":100}), true);
    let args = c.extend(json!({"seconds":120}));
    let prompt = c.prompt(&args);
    let old = prompt.challenge.clone();
    prompt.reply("cancel", Some("confirmation_mismatch"));
    c.decide("reject");
    c.denied(&args, "stale_budget_request");
    c.wrong(
        &c.extend(json!({"seconds":120})),
        |_| old,
        "confirmation_mismatch",
    );
}
