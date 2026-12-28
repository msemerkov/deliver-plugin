//! Native matrix and Gate B evidence scenarios from read_contract.py.
#![cfg(not(feature = "legacy-compat"))]
#[path = "common/bounded.rs"]
mod bounded;
mod common;
#[path = "common/schema.rs"]
mod schema;
#[path = "common/inventory.rs"]
mod snapshot;
use common::Sandbox;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use snapshot::inventory;
use std::{fs, os::unix::fs::PermissionsExt, path::Path};

fn bytes(path: impl AsRef<Path>) -> Vec<u8> {
    fs::read(path).unwrap()
}
fn digest(data: &[u8]) -> String {
    format!("{:x}", Sha256::digest(data))
}
fn save(path: impl AsRef<Path>, v: &Value) {
    fs::write(path, v.to_string()).unwrap();
}
fn load(path: impl AsRef<Path>) -> Value {
    serde_json::from_slice(&bytes(path)).unwrap()
}

struct Case {
    s: Sandbox,
    expected: std::vec::IntoIter<Value>,
    session: &'static str,
}

impl Case {
    fn new(name: &str, plan: &str, specs: bool) -> Self {
        let s = Sandbox::new();
        fs::write(s.data.join("plan.md"), plan).unwrap();
        // Only copy recorded test data. No test framework or interpreter is installed in PATH.
        let runner = if plan == "confirmed plan" {
            "echo private-output"
        } else {
            r#"if test -f .agents/deliver/cases; then /bin/cp .agents/deliver/cases "$DELIVER_TEST_REPORT"; fi"#
        };
        let mut config =
            json!({"product":["product"],"tests":["test.py"],"test":["/bin/sh","-c",runner]});
        if specs {
            config["specs"] = json!(["first.md", "second.md"]);
        }
        save(s.data.join("config.json"), &config);
        let data: Value =
            serde_json::from_str(include_str!("fixtures/proof/expected.json")).unwrap();
        let expected = data["tests"][name]
            .as_array()
            .into_iter()
            .flatten()
            .map(|n| data["responses"][n.as_u64().unwrap() as usize].clone())
            .collect::<Vec<_>>()
            .into_iter();
        Self {
            s,
            expected,
            session: "primary",
        }
    }
    fn run(&self, args: &[&str], error: Option<&str>) -> Value {
        let out = self
            .s
            .command(args)
            .env("DELIVER_SESSION_ID", self.session)
            .output()
            .unwrap();
        assert_eq!(
            out.status.code(),
            Some(i32::from(error.is_some())),
            "{args:?} {out:?}"
        );
        if let Some(reason) = error {
            assert!(out.stdout.is_empty());
            let v: Value = serde_json::from_slice(&out.stderr).unwrap();
            assert_eq!(v["accepted"], false);
            assert_eq!(v["reason"], reason, "{v}");
            v
        } else {
            assert!(out.stderr.is_empty());
            serde_json::from_slice(&out.stdout).unwrap()
        }
    }
    fn cmd(&self, args: &[&str]) -> Value {
        self.run(args, None)
    }
    fn init(&self, spec: bool) -> Value {
        let (route, class) = if spec {
            ("spec", "minor")
        } else {
            ("light", "patch")
        };
        self.cmd(&[
            "init",
            "--config",
            ".agents/deliver/config.json",
            "--base",
            "main",
            "--forge",
            "github",
            "--route",
            route,
            "--class",
            class,
            "--order",
            "code-first",
            "--host",
            "test",
        ])
    }
    fn event(&self, v: &Value, kind: &str, error: Option<&str>) -> Value {
        let rev = v["revision"].to_string();
        self.run(
            &[
                "event",
                kind,
                "--flow",
                v["flow_id"].as_str().unwrap(),
                "--rev",
                &rev,
                "--id",
                &format!("{kind}-{rev}"),
            ],
            error,
        )
    }
    fn advance(&self, v: &Value) -> Value {
        self.event(v, v["step"].as_str().unwrap(), None)
    }
    fn green(&self, test: &str) -> Value {
        let start = self.init(false);
        fs::write(self.s.wt.join("product"), "fixed").unwrap();
        let tests = self.advance(&start);
        let path = self.s.wt.join("test.py");
        fs::write(&path, test).unwrap();
        fs::set_permissions(path, fs::Permissions::from_mode(0o644)).unwrap();
        let green = self.advance(&tests);
        assert_eq!(green["step"], "green");
        green
    }
    fn state(&self) -> Value {
        load(self.s.data.join("state.json"))
    }
    fn expect(&mut self, args: &[&str]) -> Value {
        let state = self.state();
        let mut expected = self.expected.next().expect("unrecorded response");
        if expected["flow_id"] == "$FLOW" {
            expected["flow_id"] = state["flow_id"].clone();
        }
        if expected["report_sha256"] == "$REPORT" {
            expected["report_sha256"] = state["last_checks"]["test"]["report_sha256"].clone();
        }
        if expected["diff_base"] == "$HEAD" {
            expected["diff_base"] = json!(self.s.git(&["rev-parse", "main"]));
            let hash = &state["journal"][4]["evidence"]["reports_hash"];
            assert!(hash.is_string());
            expected["review"]["reports_hash"] = hash.clone();
            expected["reviews"][0]["reports_hash"] = hash.clone();
            expected["checks"]["test"]["sha256"] = state["last_checks"]["test"]["sha256"].clone();
        }
        let before = inventory(&self.s.root);
        let actual = self.cmd(args);
        assert_eq!(inventory(&self.s.root), before);
        assert_eq!(actual, expected, "{args:?}");
        actual
    }
    fn review(&self, v: &Value, edit: bool) -> Value {
        let mut files = vec![];
        for (role, file) in v["reports"].as_object().unwrap() {
            let mut doc = v["report_fields"].clone();
            doc["reviewer"] = json!(role);
            doc["verdict"] = json!("NO_OBJECTIONS");
            doc["issues"] = json!([]);
            if edit {
                doc["deviations"] = json!(["extra guard", "example --password private-demo"]);
                doc["positive_notes"] = json!(["private-note"]);
                doc["issues"] = json!([{
                    "id":"M1", "severity":"MINOR", "owner":"tester", "confidence":"CONFIRMED",
                    "rule":"quality", "location":"test.py:1", "summary":"missing assertion",
                    "fix":"token=private-value", "source":role, "raw":"private-raw"
                }]);
            }
            let path = self.s.wt.join(file.as_str().unwrap());
            save(&path, &doc);
            files.push(path);
        }
        let gate = self.advance(v);
        assert_eq!(gate["step"], "gate_b");
        if edit {
            for f in files {
                fs::remove_file(f).unwrap();
            }
        }
        gate
    }
}
impl Drop for Case {
    fn drop(&mut self) {
        if !std::thread::panicking() {
            assert_eq!(self.expected.len(), 0, "unconsumed reference responses");
        }
    }
}
#[path = "proof/evidence.rs"]
mod evidence;
#[path = "proof/matrix.rs"]
mod matrix;
