//! Run the inherited Matrix methods against the write path. proof.rs already
//! checks the read projections, here GREEN must commit exactly one attempt.
use super::{json, Flow, Value};
use sha2::{Digest, Sha256};
use std::{fs, os::unix::fs::PermissionsExt, path::Path};
#[path = "../common/inventory.rs"]
mod snapshot;
use snapshot::inventory;

fn save(path: impl AsRef<Path>, v: &Value) {
    super::save(path, v.to_string());
}
fn bytes(path: impl AsRef<Path>) -> Vec<u8> {
    fs::read(path).unwrap()
}
fn digest(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

struct Case {
    flow: Flow,
    session: &'static str,
    specs: bool,
    expected: std::vec::IntoIter<Value>,
}
impl std::ops::Deref for Case {
    type Target = Flow;
    fn deref(&self) -> &Flow {
        &self.flow
    }
}

impl Case {
    fn new(name: &str, plan: &str, specs: bool) -> Self {
        let flow = Flow::new();
        flow.write("plan.md", plan);
        let data: Value =
            serde_json::from_str(include_str!("../fixtures/proof/expected.json")).unwrap();
        let expected = data["tests"][name]
            .as_array()
            .into_iter()
            .flatten()
            .map(|n| data["responses"][n.as_u64().unwrap() as usize].clone())
            .collect::<Vec<_>>()
            .into_iter();
        Self {
            flow,
            session: "primary",
            specs,
            expected,
        }
    }
    fn init(&self, spec: bool) -> Value {
        let runner = super::shell(
            r#"if [ -f .agents/deliver/cases ]; then
 IFS= read -r cases < .agents/deliver/cases
 printf '%s' "$cases" > "$DELIVER_TEST_REPORT"
fi"#,
        );
        let mut config = json!({"product":["product"],"tests":["test.py"],"test":runner});
        if self.specs {
            config["specs"] = json!(["first.md", "second.md"]);
        }
        self.write("config.json", &config.to_string());
        self.cmd(&[
            "init",
            "--config",
            ".agents/deliver/config.json",
            "--host",
            "test",
            "--base",
            "main",
            "--order",
            "code-first",
            "--class",
            if spec { "minor" } else { "patch" },
            "--route",
            if spec { "spec" } else { "light" },
        ])
    }
    fn state(&self) -> Value {
        self.flow.load()
    }
    fn run(&self, args: &[&str], error: Option<&str>) -> Value {
        if self.session == "primary" {
            return self.flow.call(args, error);
        }
        assert!(error.is_none());
        let out = super::bounded::output(
            self.s.command(args).env("DELIVER_SESSION_ID", self.session),
            30,
        );
        assert!(out.status.success() && out.stderr.is_empty(), "{out:?}");
        serde_json::from_slice(&out.stdout).unwrap()
    }
    fn cmd(&self, args: &[&str]) -> Value {
        self.run(args, None)
    }
    fn green(&self, test: &str) -> Value {
        assert_eq!(test, "pass");
        self.flow.green(&self.init(false))
    }
    fn advance(&self, v: &Value) -> Value {
        let args = [
            "event",
            "green",
            "--flow",
            v["flow_id"].as_str().unwrap(),
            "--rev",
            &v["revision"].to_string(),
            "--id",
            &format!("green{}", v["revision"]),
        ];
        assert_eq!(v["step"], "green");
        let before = bytes(&self.state);
        let reply = self.cmd(&args);
        let state = self.state();
        if self.session != "primary" {
            assert_eq!(reply["duplicate"], true);
            assert_eq!(before, bytes(&self.state));
            return reply;
        }
        assert_eq!(reply["step"], "review");
        let rev = v["revision"].as_u64().unwrap() + 1;
        assert_eq!(state["revision"], rev);
        let rows = state["journal"].as_array().unwrap();
        assert_eq!(rows.len(), rev as usize + 1);
        let row = rows.last().unwrap();
        assert_eq!(row["type"], "green");
        let check = &row["evidence"]["checks"]["test"];
        assert_eq!(check["exit"], 0);
        assert_eq!(
            check["sha256"],
            digest(&bytes(self.s.wt.join(check["log"].as_str().unwrap())))
        );
        let cases = self.s.data.join("cases");
        if cases.exists() {
            let report = self.s.wt.join(check["report"].as_str().unwrap());
            assert_eq!(bytes(report), bytes(&cases));
            assert_eq!(check["report_sha256"], digest(&bytes(cases)));
            assert_eq!(self.cmd(&["matrix"])["green_revision"], rev);
        }
        self.s.assert_main_intact();
        reply
    }
    fn review(&self, v: &Value, edit: bool) {
        assert!(!edit);
        self.reports(v);
        assert_eq!(self.flow.advance(v)["step"], "gate_b");
    }
    fn expect(&mut self, args: &[&str]) -> Value {
        let mut wanted = self.expected.next().unwrap();
        let state = self.state();
        if wanted["flow_id"] == "$FLOW" {
            wanted["flow_id"] = state["flow_id"].clone();
        }
        if wanted["report_sha256"] == "$REPORT" {
            wanted["report_sha256"] = state["last_checks"]["test"]["report_sha256"].clone();
        }
        let actual = self.cmd(args);
        assert_eq!(actual, wanted);
        actual
    }
}
impl Drop for Case {
    fn drop(&mut self) {
        if !std::thread::panicking() {
            assert_eq!(self.expected.len(), 0);
        }
    }
}

#[path = "../proof/matrix.rs"]
mod execution;
