//! The native and crash-injection binaries share the exact same v1 bytes and
//! recorded 2.8 expectations. The JUnit command is inert during migration.
use super::common::Sandbox;
pub(super) use crate::test_hash as hash;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs,
    os::unix::fs::{MetadataExt, PermissionsExt},
    path::{Path, PathBuf},
};

pub const ARGS: &[&str] = &["migrate", "--config", ".agents/deliver/config.json"];

pub struct Legacy {
    pub s: Sandbox,
    pub data: Value,
    pub original: Vec<u8>,
    pub state: PathBuf,
    pub backup: PathBuf,
    pub metrics: PathBuf,
}

pub fn overlay(mut base: Value, patch: &Value) -> Value {
    base.as_object_mut()
        .unwrap()
        .extend(patch.as_object().unwrap().clone());
    base
}

// Reproduce snapshot_cache.key from the index, live metadata and 2.8's
// working-file hashes. Both product files are dirty. The untracked profile
// participates in the snapshot but must never contribute a cache key.
fn fingerprint_keys(s: &Sandbox, reference: &Value) -> Vec<u8> {
    let mut keys = Vec::new();
    for (root, snapshot) in [(&s.wt, "before"), (&s.main, "main_before")] {
        let index = s.git(&["-C", root.to_str().unwrap(), "ls-files", "--stage", "-z"]);
        for row in index.split_terminator('\0') {
            let (stage, name) = row.split_once('\t').unwrap();
            assert!(stage.starts_with("100") && stage.ends_with(" 0"));
            let path = root.join(name);
            let m = path.symlink_metadata().unwrap();
            assert!(m.is_file());
            let ns = |sec: i64, nsec: i64| sec * 1_000_000_000 + nsec;
            let fingerprint = reference[snapshot]["files"][name].as_str().unwrap();
            let fields = format!(
                "{}\0{stage}\0{}:{}:{}:{}:{}:{}:{fingerprint}",
                path.display(),
                m.dev(),
                m.ino(),
                m.mode(),
                m.len(),
                ns(m.ctime(), m.ctime_nsec()),
                ns(m.mtime(), m.mtime_nsec()),
            );
            keys.extend_from_slice(&Sha256::digest(fields));
        }
    }
    assert_eq!(keys.len(), 4 * 32);
    keys
}

impl Legacy {
    pub fn new() -> Self {
        let s = Sandbox::new();
        let data: Value =
            serde_json::from_str(include_str!("../fixtures/migration/cases.json")).unwrap();
        assert_eq!(data["state"]["diff_base"], s.git(&["rev-parse", "HEAD"]));
        let state = s.data.join("state.json");
        let backup = s.data.join("state.v1.json");
        let metrics = s.main.join(".git/deliver-metrics");
        fs::write(s.data.join("plan.md"), "approved").unwrap();
        fs::write(s.data.join("config.json"), data["config"].to_string()).unwrap();
        fs::write(s.wt.join("product"), "unfinished work").unwrap();
        let profile = s.wt.join(".deliver.yaml");
        fs::write(&profile, "invalid: profile").unwrap();
        fs::set_permissions(profile, fs::Permissions::from_mode(0o644)).unwrap();
        let original = data["source"]
            .as_str()
            .unwrap()
            .replace("\"$WORK\"", &json!(s.wt).to_string())
            .into_bytes();
        fs::write(&state, &original).unwrap();
        Self {
            s,
            data,
            original,
            state,
            backup,
            metrics,
        }
    }

    pub fn intact(&self) {
        assert_eq!(
            fs::read(self.s.wt.join("product")).unwrap(),
            b"unfinished work"
        );
        assert_eq!(
            fs::read(self.s.main.join("product")).unwrap(),
            b"unsaved user edits"
        );
        assert_eq!(
            fs::read(self.s.main.join(".gitignore")).unwrap(),
            b".agents/\n"
        );
        assert_eq!(fs::read_dir(&self.s.main).unwrap().count(), 3);
    }

    // The paths, UUID, protocol version and timestamp belong to this particular
    // installation. No step, request digest, log entry or metric is discarded.
    fn normalize(&self, mut value: Value, flow: &str, root: &Path) -> Value {
        if value.get("flow_id").is_some() {
            assert_eq!(value["flow_id"], "$FLOW");
            value["flow_id"] = json!(flow);
        }
        if value.get("plugin_version").is_some() {
            assert_eq!(value["plugin_version"], "2.8.0");
            value["plugin_version"] = json!(env!("CARGO_PKG_VERSION"));
        }
        if let Some(path) = value["instructions"]["path"].as_str() {
            value["instructions"]["path"] =
                json!(root.join(path.strip_prefix("$PLUGIN/").unwrap()));
        }
        value
    }

    pub fn check(&self, name: &str, reply: &Value, root: &Path, interrupted: bool) -> Value {
        let case = &self.data["accepted"][name];
        let mut doc: Value = serde_json::from_slice(&fs::read(&self.state).unwrap()).unwrap();
        let checksum = doc.as_object_mut().unwrap().remove("checksum").unwrap();
        assert_eq!(checksum, hash::digest(&doc));
        let flow = reply["flow_id"].as_str().unwrap();
        assert!(!flow.is_empty());
        assert_eq!(fs::read(&self.backup).unwrap(), self.original);
        assert_eq!(
            fs::metadata(&self.backup).unwrap().permissions().mode() & 0o777,
            0o600
        );
        let mut expected = self.normalize(
            overlay(self.data["state"].clone(), &case["state"]),
            flow,
            root,
        );
        expected["worktree"] = json!(self.s.wt);
        expected["main"] = json!(self.s.main);
        let at = doc["journal"][0]["at"].as_str().unwrap();
        chrono::DateTime::parse_from_rfc3339(at).unwrap();
        expected["journal"][0]["at"] = json!(at);
        let keys = fingerprint_keys(&self.s, &expected);
        assert_eq!(
            fs::read(self.s.data.join("fingerprints.bin")).unwrap(),
            keys
        );
        // A crash before state commit can leave a cache without a binding.
        if !interrupted || doc.get("fingerprint_cache").is_some() {
            expected["fingerprint_cache"] = json!(format!("{:x}", Sha256::digest(keys)));
        }
        assert_eq!(doc, expected, "state: {name}");
        let result = self.normalize(
            overlay(self.data["result"].clone(), &case["result"]),
            flow,
            root,
        );
        assert_eq!(*reply, result, "reply: {name}");
        let metric = self
            .metrics
            .join(format!("{:x}.json", Sha256::digest(flow.as_bytes())));
        let rows: Vec<_> = fs::read_dir(&self.metrics)
            .unwrap()
            .map(|x| x.unwrap().path())
            .filter(|p| p.extension().is_some_and(|e| e == "json"))
            .collect();
        assert_eq!(rows, [metric.clone()]);
        let row: Value = serde_json::from_slice(&fs::read(metric).unwrap()).unwrap();
        let mut target =
            self.normalize(overlay(self.data["row"].clone(), &case["row"]), flow, root);
        for key in ["started", "updated"] {
            target[key] = json!(at.replace('Z', "+00:00"));
        }
        assert_eq!(row, target, "metric: {name}");
        assert_eq!(
            fs::read(self.s.data.join("progress.json")).unwrap(),
            case["progress"].as_str().unwrap().as_bytes()
        );
        self.intact();
        match case.get("retry") {
            Some(value) => self.normalize(value.clone(), flow, root),
            None => result,
        }
    }
}
