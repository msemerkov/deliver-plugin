//! Native terminal decisions in isolated worktrees, with oracle state from 2.8.
#![cfg(not(feature = "legacy-compat"))]
#[path = "common/bounded.rs"]
mod bounded;
mod common;
#[path = "common/hash.rs"]
mod hash;
#[path = "operator/decisions.rs"]
mod operator;
#[path = "operator/budget.rs"]
mod operator_budget;
#[path = "operator/races.rs"]
mod operator_races;
#[path = "operator/terminal.rs"]
mod terminal;

use chrono::{DateTime, SecondsFormat, Utc};
use common::Sandbox;
use serde_json::{json, Value};
use std::{
    fs,
    os::unix::fs::PermissionsExt,
    path::{Component, Path, PathBuf},
    process::Command,
    time::SystemTime,
};
use terminal::Prompt;

fn load(file: &Path) -> Value {
    serde_json::from_slice(&fs::read(file).unwrap()).unwrap()
}
fn write(path: &Path, data: impl AsRef<[u8]>) {
    fs::write(path, data).unwrap();
    fs::set_permissions(path, fs::Permissions::from_mode(0o644)).unwrap();
}
fn fixture(name: &str) -> Value {
    load(
        &Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("tests/fixtures/operator")
            .join(format!("{name}.json")),
    )
}
fn now() -> Value {
    json!(DateTime::<Utc>::from(SystemTime::now()).to_rfc3339_opts(SecondsFormat::Secs, false))
}
type Args = Vec<String>;
struct Case {
    s: Sandbox,
    path: PathBuf,
    user: PathBuf,
}
impl Case {
    fn new(name: &str) -> Self {
        let s = Sandbox::new();
        let mut data = fixture(name);
        for (file, text) in data["files"].as_object().unwrap() {
            let rel = Path::new(file);
            assert!(rel.components().all(|c| matches!(c, Component::Normal(_))));
            assert!(
                rel.starts_with(".agents/deliver")
                    || matches!(file.as_str(), ".gitignore" | "product")
            );
            let path = s.wt.join(file);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            write(&path, text.as_str().unwrap());
        }
        let st = &mut data["state"];
        st["main"] = json!(s.main);
        st["worktree"] = json!(s.wt);
        assert_eq!(
            s.git(&["rev-parse", "HEAD"]),
            st["diff_base"].as_str().unwrap()
        );
        if st["config"]["task_budget"].get("seconds").is_some() && st["revision"] == 0 {
            st["journal"][0]["at"] = now()
        }
        let user = s.main.join("product");
        if matches!(name, "base" | "limits" | "metered") {
            write(&user, "private change")
        }
        let path = s.data.join(if name == "shadow" {
            "shadow.json"
        } else {
            "state.json"
        });
        let c = Self { s, path, user };
        c.save(st.clone());
        c
    }
    fn save(&self, mut st: Value) {
        st["checksum"] = json!(hash::digest(&st));
        fs::write(&self.path, st.to_string()).unwrap();
    }
    fn state(&self) -> Value {
        let mut st = load(&self.path);
        let d = st.as_object_mut().unwrap().remove("checksum").unwrap();
        assert_eq!(d, hash::digest(&st));
        st
    }
    fn configure(&self, limits: Value, interactive: bool) {
        let mut st = self.state();
        if !interactive {
            st["config"]
                .as_object_mut()
                .unwrap()
                .remove("main_checkout");
        }
        if !limits.is_null() {
            st["config"]["task_budget"] = limits
        }
        if st["config"]["task_budget"].get("seconds").is_some() {
            st["journal"][0]["at"] = now()
        }
        self.save(st)
    }
    fn request(&self, limits: Option<Value>) -> Args {
        let st = self.state();
        let mut args = vec![];
        if st["mode"] == "shadow" {
            args.push("--shadow".into())
        }
        let cmd = if limits.is_some() {
            "extend-budget"
        } else {
            "review-main"
        };
        args.extend([
            cmd.into(),
            "--flow".into(),
            st["flow_id"].as_str().unwrap().into(),
            "--rev".into(),
            st["revision"].to_string(),
        ]);
        if let Some(value) = limits {
            args.extend(["--limits".into(), value.to_string()])
        }
        args
    }
    fn main(&self) -> Args {
        self.request(None)
    }
    fn extend(&self, limits: Value) -> Args {
        self.request(Some(limits))
    }
    fn command(&self, args: &Args) -> Command {
        let mut cmd = self.s.command(&[]);
        cmd.env_remove("DELIVER_SESSION_ID").args(args);
        if self.state()["session_id"] == "root" {
            cmd.env("DELIVER_SESSION_ID", "root");
        }
        cmd
    }
    fn denied(&self, args: &Args, reason: &str) {
        let before = fs::read(&self.path).unwrap();
        let out = bounded::output(&mut self.command(args), 15);
        assert_eq!(out.status.code(), Some(1), "{out:?}");
        assert!(out.stdout.is_empty());
        let reply: Value = serde_json::from_slice(&out.stderr).unwrap();
        assert_eq!(reply["reason"], reason);
        assert_eq!(fs::read(&self.path).unwrap(), before);
    }
    fn read(&self, cmd: &str) -> Value {
        let out = bounded::output(self.s.command(&[cmd]).env_remove("DELIVER_SESSION_ID"), 15);
        assert!(out.status.success() && out.stderr.is_empty(), "{out:?}");
        serde_json::from_slice(&out.stdout).unwrap()
    }
    fn prompt(&self, args: &Args) -> Prompt {
        Prompt::open(&mut self.command(args))
    }
    fn wrong(&self, args: &Args, answer: impl FnOnce(&str) -> String, reason: &str) {
        let before = fs::read(&self.path).unwrap();
        let p = self.prompt(args);
        let line = answer(&p.challenge);
        p.reply(&line, Some(reason));
        assert_eq!(fs::read(&self.path).unwrap(), before);
    }
    fn tree(&self) -> String {
        self.s
            .git(&["-C", self.s.main.to_str().unwrap(), "write-tree"])
    }
    fn stage_main(&self) {
        self.s
            .git(&["-C", self.s.main.to_str().unwrap(), "add", "product"]);
    }
}

fn time(value: &Value) -> DateTime<Utc> {
    DateTime::parse_from_rfc3339(value.as_str().unwrap())
        .unwrap()
        .with_timezone(&Utc)
}
fn verify_time(value: &Value, before: SystemTime) {
    let instant = SystemTime::from(time(value));
    let tolerance = std::time::Duration::from_secs(1);
    assert!(instant + tolerance >= before && instant <= SystemTime::now() + tolerance);
}

impl Case {
    fn projections(&self, st: &Value, oracle: &Value) {
        assert_eq!(load(&self.s.data.join("progress.json")), oracle["progress"]);
        let dir = self.s.main.join(".git/deliver-metrics");
        let mut files = fs::read_dir(dir)
            .unwrap()
            .map(|x| x.unwrap().path())
            .filter(|p| p.extension().is_some_and(|ext| ext == "json"));
        let actual = load(&files.next().unwrap());
        assert!(files.next().is_none());
        let mut metrics = oracle["metrics"].clone();
        let journal = st["journal"].as_array().unwrap();
        let cutoff = time(&journal.last().unwrap()["at"]);
        let mut total = 0.;
        let mut stages = BTreeMap::<String, f64>::new();
        for rows in journal.windows(2) {
            let stage = rows[0]["next_step"].as_str().unwrap();
            let elapsed = (time(&rows[1]["at"]).min(cutoff) - time(&rows[0]["at"]))
                .num_microseconds()
                .unwrap()
                .max(0) as f64
                / 1e6;
            *stages.entry(stage.into()).or_default() += elapsed;
            if !stage.starts_with("gate_") {
                total += elapsed
            }
        }
        metrics["stage_seconds"] = json!(stages);
        metrics["seconds"] = json!(total);
        assert_eq!(time(&actual["started"]), time(&journal[0]["at"]));
        metrics["started"] = actual["started"].clone();
        assert_eq!(time(&actual["updated"]), cutoff);
        metrics["updated"] = actual["updated"].clone();
        assert_eq!(actual, metrics);
    }

    fn decide(&self, name: &str) -> String {
        let mut doc = fixture(name);
        let mut expected = self.state();
        let choice = doc["reply"]["decision"].as_str().unwrap().to_owned();
        doc["preview"]["main"] = json!(self.s.main);
        let p = self.prompt(&self.main());
        assert_eq!(p.preview, doc["preview"]);
        let challenge = p.challenge.clone();
        if name == "sanitized" {
            assert!(!p.preview.to_string().contains("password=private"));
            doc["preview"]["files"]["added"][0] = json!("password=private");
        }
        assert_eq!(
            challenge,
            format!("approve {}", &hash::digest(&doc["preview"])[..12])
        );
        let start = SystemTime::now();
        let reply = p.reply(&challenge.replace("approve", &choice), None);
        assert_eq!(reply, doc["reply"]);
        let actual = self.state();
        let last = actual["journal"].as_array().unwrap().last().unwrap();
        assert!(
            regex::Regex::new("^[a-f0-9]{12}4[a-f0-9]{3}[89ab][a-f0-9]{15}$")
                .unwrap()
                .is_match(last["event_id"].as_str().unwrap())
        );
        verify_time(&last["at"], start);
        let change = doc["change"].as_object_mut().unwrap();
        let mut row = change.remove("journal").unwrap();
        row["request"] = json!(hash::digest(&json!([doc["preview"], choice])));
        row["at"] = last["at"].clone();
        row["event_id"] = last["event_id"].clone();
        expected["journal"].as_array_mut().unwrap().push(row);
        expected
            .as_object_mut()
            .unwrap()
            .extend(doc["change"].as_object().unwrap().clone());
        assert_eq!(actual, expected);
        self.projections(&actual, &doc);
        challenge
    }
}
use std::collections::BTreeMap;
