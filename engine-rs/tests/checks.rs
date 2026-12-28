//! Native check execution, worktree isolation and evidence from checks_contract.py.
#![cfg(not(feature = "legacy-compat"))]
#[path = "common/bounded.rs"]
mod bounded;
mod common;
#[path = "checks/flow.rs"]
mod flow;
#[path = "common/hash.rs"]
mod hash;
#[path = "checks/local.rs"]
mod local;
#[path = "checks/mixed.rs"]
mod mixed;
#[path = "checks/pair.rs"]
mod pair;
#[path = "checks/regression.rs"]
mod regression;
#[path = "common/schema.rs"]
mod schema;
#[path = "checks/tape.rs"]
mod tape;
use flow::{doc, read, save, Flow};
use serde_json::{json, Value};
use std::{
    fs,
    os::unix::fs::symlink,
    path::{Path, PathBuf},
};

fn shell(script: &str) -> Value {
    json!(["/bin/sh", "-c", script])
}

impl Flow {
    fn start(&self, extra: Value, order: &str, route: &str) -> Value {
        let mut config =
            json!({"product":["product"],"tests":["test.py"],"expected_failure":"broken"});
        config
            .as_object_mut()
            .unwrap()
            .extend(extra.as_object().unwrap().clone());
        self.write("config.json", &config.to_string());
        self.cmd(&[
            "init",
            "--config",
            ".agents/deliver/config.json",
            "--host",
            "test",
            "--class",
            if route == "light" { "patch" } else { "major" },
            "--route",
            route,
            "--base",
            "main",
            "--order",
            order,
            "--data-class",
            "fixture",
        ])
    }
    fn event(&self, v: &Value, kind: &str, error: Option<&str>) -> Value {
        let rev = v["revision"].to_string();
        let mut args = if kind == "run" {
            vec!["run", "--compact"]
        } else {
            vec!["event", kind]
        };
        let id = format!("{kind}{rev}");
        args.extend([
            "--flow",
            v["flow_id"].as_str().unwrap(),
            "--rev",
            &rev,
            "--id",
            &id,
        ]);
        self.call(&args, error)
    }
    fn send(&self, v: &Value, kind: &str) -> Value {
        self.event(v, kind, None)
    }
    fn advance(&self, v: &Value) -> Value {
        self.send(v, v["step"].as_str().unwrap())
    }
    fn report(&self, v: &Value, role: &str) {
        let mut doc = v["report_fields"].clone();
        doc["reviewer"] = json!(role);
        doc["verdict"] = json!("NO_OBJECTIONS");
        doc["issues"] = json!([]);
        self.put(v["reports"][role].as_str().unwrap(), &doc.to_string());
    }
    fn reports(&self, v: &Value) {
        for role in v["reports"].as_object().unwrap().keys() {
            self.report(v, role)
        }
    }
}
#[path = "checks/matrix.rs"]
mod checks_matrix;
