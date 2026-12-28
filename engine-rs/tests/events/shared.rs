//! Recorded state, transitions and responses from deliver--v2.8.0. All writes
//! are confined to a linked checkout with deterministic branch and commit.
use super::common::Sandbox;
use chrono::DateTime;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeMap,
    fs,
    path::{Path, PathBuf},
};

use crate::test_hash as hash;
pub use hash::digest;

pub fn load(path: &Path) -> Value {
    serde_json::from_slice(&fs::read(path).unwrap()).unwrap()
}

pub fn state(path: &Path) -> Value {
    let mut state = load(path);
    let sum = state.as_object_mut().unwrap().remove("checksum").unwrap();
    assert_eq!(sum, digest(&state));
    state
}

pub fn persist(path: &Path, doc: &Value) {
    let mut written = doc.clone();
    written["checksum"] = json!(digest(doc));
    fs::write(path, written.to_string()).unwrap()
}

pub struct Run {
    pub s: Sandbox,
    pub path: PathBuf,
    pub metric: PathBuf,
    pub calls: Vec<Value>,
}
// Resolve fixture tokens once. An actual path may itself contain a dollar
// sign, quotes, or even the exact spelling of another token.
pub fn expand(value: &mut Value, main: &Path, work: &Path, plugin: &Path) {
    match value {
        Value::Array(values) => {
            for item in values {
                expand(item, main, work, plugin);
            }
        }
        Value::Object(fields) => {
            for item in fields.values_mut() {
                expand(item, main, work, plugin);
            }
        }
        Value::String(s) if s == "$MAIN" => *value = json!(main),
        Value::String(s) if s == "$WORK" => *value = json!(work),
        Value::String(s) => {
            if let Some(path) = s.strip_prefix("$PLUGIN/") {
                *value = json!(plugin.join(path));
            }
        }
        _ => {}
    }
}
impl Run {
    pub fn new(key: &str, plugin: &Path) -> Self {
        let s = Sandbox::new();
        let data = include_str!("../fixtures/events/cases.json");
        let mut fixture: Value = serde_json::from_str(data).unwrap();
        expand(&mut fixture, &s.main, &s.wt, plugin);
        let case = &fixture["cases"][key];
        let first = &fixture["starts"][case["start"].as_str().unwrap()];
        assert_eq!(first["diff_base"], s.git(&["rev-parse", "HEAD"]));
        fs::write(s.data.join("plan.md"), "approved").unwrap();
        let path = s.data.join(if first["mode"] == "shadow" {
            "shadow.json"
        } else {
            "state.json"
        });
        persist(&path, first);
        let metric = s.main.join(".git/deliver-metrics").join(format!(
            "{:x}.json",
            Sha256::digest(first["flow_id"].as_str().unwrap())
        ));
        Self {
            s,
            path,
            metric,
            calls: case["steps"].as_array().unwrap().clone(),
        }
    }

    pub fn projections(&self, call: &Value) {
        let doc = state(&self.path);
        if doc["mode"] == "shadow" {
            assert!(!self.s.data.join("progress.json").exists());
            assert!(!self.s.data.join("state.json").exists());
        } else {
            assert_eq!(load(&self.s.data.join("progress.json")), call["progress"]);
        }
        let mut metrics = load(&self.metric);
        let rows = doc["journal"].as_array().unwrap();
        let at = |row: &Value| DateTime::parse_from_rfc3339(row["at"].as_str().unwrap()).unwrap();
        let mut stages = BTreeMap::<&str, f64>::new();
        let mut elapsed = 0.0;
        for pair in rows.windows(2) {
            let label = pair[0]["next_step"].as_str().unwrap();
            let delta = (at(&pair[1]) - at(&pair[0]))
                .num_microseconds()
                .unwrap()
                .max(0) as f64
                / 1e6;
            *stages.entry(label).or_default() += delta;
            if !label.starts_with("gate_") && !matches!(label, "blocked" | "aborted" | "done") {
                elapsed += delta;
            }
        }
        let fields = metrics.as_object_mut().unwrap();
        let stage_times = fields.remove("stage_seconds").unwrap();
        assert_eq!(stage_times.as_object().unwrap().len(), stages.len());
        for (stage, seconds) in stages {
            assert!((stage_times[stage].as_f64().unwrap() - seconds).abs() < 1e-6);
        }
        assert!((fields.remove("seconds").unwrap().as_f64().unwrap() - elapsed).abs() < 1e-6);
        assert_eq!(
            DateTime::parse_from_rfc3339(fields.remove("updated").unwrap().as_str().unwrap())
                .unwrap(),
            at(rows.last().unwrap())
        );
        assert_eq!(metrics, call["metrics"]);
    }
}
