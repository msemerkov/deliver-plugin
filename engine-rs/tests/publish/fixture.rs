use crate::{test_hash::digest, test_sandbox::Sandbox};
use chrono::DateTime;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs,
    os::unix::fs::PermissionsExt,
    path::{Path, PathBuf},
    process::Command,
};

pub struct Fixture {
    pub s: Sandbox,
    pub data: Value,
    pub origin: String,
    pub path: PathBuf,
    pub tools: PathBuf,
    pub initial: Vec<u8>,
}

fn read(path: &Path) -> Value {
    serde_json::from_slice(&fs::read(path).unwrap()).unwrap()
}

fn restore_transcript(s: &Sandbox, data: &Value) {
    let state = &data["ready"];
    let mut fields = json!([
        state["flow_id"],
        4,
        "gate_b",
        "claude",
        "primary",
        state["snapshot"],
        state["spec_hash"],
        state["contract_hash"],
        state["diff_base"],
        state["config"]
    ]);
    let auto = state["config"]["auto_publish"] == true;
    if auto {
        fields
            .as_array_mut()
            .unwrap()
            .push(state["journal"][5]["evidence"]["publication_plan"].clone());
    }
    let binding = digest(&json!([s.main, s.wt, fields]));
    let prompt = if auto {
        "Принять изменения и опубликовать их? (да/нет)"
    } else {
        "Принять изменения? (да/нет)"
    };
    let row = |role: &str, content: Value| json!({"type":role,"timestamp":data["message_at"],"sessionId":"primary","cwd":s.main,"message":{"role":role,"content":content}});
    let lines = [
        row(
            "user",
            json!([{"type":"tool_result","content":json!({"chat_binding":binding}).to_string()}]),
        ),
        row("assistant", json!([{"type":"text","text":prompt}])),
        row("user", json!("да")),
    ];
    let path = s.root.join(".claude/projects/demo/primary.jsonl");
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(
        &path,
        lines.iter().map(|r| format!("{r}\n")).collect::<String>(),
    )
    .unwrap();
    fs::set_permissions(path, fs::Permissions::from_mode(0o600)).unwrap();
}

pub fn save(path: &Path, state: &Value) {
    let mut value = state.clone();
    value["checksum"] = json!(digest(state));
    fs::write(path, value.to_string()).unwrap();
}

impl Fixture {
    pub fn new(name: &str) -> Self {
        let s = Sandbox::new();
        let tools = s.root.join("clients");
        fs::create_dir(&tools).unwrap();
        for tool in ["git", "gh", "glab"] {
            let path = tools.join(tool);
            fs::write(&path, include_str!("client.sh")).unwrap();
            fs::set_permissions(path, fs::Permissions::from_mode(0o700)).unwrap();
        }
        let origin = format!(
            "{:x}",
            Sha256::digest(s.root.join("origin.git").as_os_str().as_encoded_bytes())
        );
        let mut flows: Value = serde_json::from_str(
            &include_str!("../fixtures/publish/flows.json").replace("$ORIGIN", &origin),
        )
        .unwrap();
        let mut data = flows.as_object_mut().unwrap().remove(name).unwrap();
        assert_eq!(
            s.git(&["rev-parse", "HEAD"]),
            data["base"].as_str().unwrap()
        );
        data["ready"]["main"] = json!(s.main);
        data["ready"]["worktree"] = json!(s.wt);
        if let Some(rel) = data["out"]["instructions"]["path"].as_str() {
            let exe = std::env::current_exe().unwrap().canonicalize().unwrap();
            let plugin = exe
                .ancestors()
                .find(|p| p.ends_with("engine-rs"))
                .and_then(Path::parent)
                .unwrap_or(Path::new(""));
            data["out"]["instructions"]["path"] = json!(plugin.join(rel));
        }
        fs::write(s.wt.join("product"), "updated").unwrap();
        let path = s.data.join("state.json");
        save(&path, &data["ready"]);
        let initial = fs::read(&path).unwrap();
        restore_transcript(&s, &data);
        Self {
            s,
            data,
            origin,
            path,
            tools,
            initial,
        }
    }

    pub fn state(&self) -> Value {
        let mut state = read(&self.path);
        let checksum = state.as_object_mut().unwrap().remove("checksum").unwrap();
        assert_eq!(checksum, digest(&state));
        state
    }

    pub fn configure(&self, cmd: &mut Command) {
        cmd.env(
            "REAL_GIT",
            self.s.root.join("tools/git").canonicalize().unwrap(),
        )
        .env("PATH", &self.tools)
        .env("GIT_AUTHOR_DATE", "2025-01-01T00:00:00Z")
        .env("GIT_COMMITTER_DATE", "2025-01-01T00:00:00Z");
    }

    pub fn ship(&self) -> Vec<&str> {
        vec![
            "ship",
            "--polls",
            "1",
            "--flow",
            self.data["ready"]["flow_id"].as_str().unwrap(),
            "--rev",
            "5",
        ]
    }
    pub fn event(&self) -> Vec<&str> {
        vec![
            "event",
            "published",
            "--flow",
            self.data["ready"]["flow_id"].as_str().unwrap(),
            "--rev",
            "5",
            "--id",
            "pub",
        ]
    }
    pub fn other(&self) -> PathBuf {
        let other = self.s.root.join("other.git");
        self.s
            .git(&["clone", "--bare", "../origin.git", other.to_str().unwrap()]);
        other
    }

    pub fn compare(&self, answer: &Value, manual: bool) {
        assert_eq!(answer, &self.data["out"]);
        let mut expected = self.data["ready"].clone();
        for (k, v) in self.data["patch"].as_object().unwrap() {
            expected[k] = v.clone();
        }
        let mut actual = self.state();
        if manual {
            // The origin binding on manual publication is a native addition.
            assert_eq!(
                actual.as_object_mut().unwrap().remove("ci_origin"),
                Some(json!(self.origin))
            );
        }
        for row in self.data["append"].as_array().unwrap() {
            let i = expected["journal"].as_array().unwrap().len();
            let mut item = row.clone();
            item["at"] = actual["journal"][i]["at"].clone();
            expected["journal"].as_array_mut().unwrap().push(item);
        }
        for (key, value) in expected.as_object().unwrap() {
            assert_eq!(&actual[key], value, "{key}");
        }
        assert_eq!(actual, expected);
        if !manual {
            let reads = fs::read_to_string(self.tools.join("reads")).unwrap();
            let calls: Vec<_> = reads
                .lines()
                .map(|line| line.split('\t').collect::<Vec<_>>())
                .collect();
            assert_eq!(json!(calls), self.data["reads"]);
        }
    }

    pub fn once(&self) {
        assert_eq!(
            fs::read(self.tools.join("writes")).unwrap(),
            b"commit\npush\nrequest\n"
        );
        assert_eq!(self.s.git(&["rev-list", "--count", "main..HEAD"]), "1");
        assert_eq!(
            self.s.git(&["rev-parse", "HEAD"]),
            self.s
                .git(&["--git-dir=../origin.git", "rev-parse", "feature/demo"])
        );
        let state = self.state();
        let journal = state["journal"].as_array().unwrap();
        assert_eq!(
            journal
                .iter()
                .filter(|row| row["type"] == "published")
                .count(),
            1
        );
        assert_eq!(state["mr_id"], "42");
        assert_eq!(state["publication"].get("intent"), Some(&Value::Null));
        assert_eq!(
            read(&self.s.data.join("progress.json")),
            self.data["progress"]
        );
        let mut expected = self.data["metrics"].clone();
        let time = |row: &Value| DateTime::parse_from_rfc3339(row["at"].as_str().unwrap()).unwrap();
        let mut seconds = 0.0;
        for pair in journal.windows(2) {
            let stage = pair[0]["next_step"].as_str().unwrap();
            let elapsed = (time(&pair[1]) - time(&pair[0]))
                .num_microseconds()
                .unwrap() as f64
                / 1e6;
            assert!(elapsed >= 0.0);
            expected["stage_seconds"][stage] = json!(elapsed);
            if stage != "gate_b" {
                seconds += elapsed
            }
        }
        expected["seconds"] = json!(seconds);
        let mut files = fs::read_dir(self.s.main.join(".git/deliver-metrics")).unwrap();
        let mut actual = read(&files.next().unwrap().unwrap().path());
        assert!(files.next().is_none());
        let updated = actual.as_object_mut().unwrap().remove("updated").unwrap();
        assert_eq!(
            DateTime::parse_from_rfc3339(updated.as_str().unwrap()).unwrap(),
            time(journal.last().unwrap())
        );
        assert_eq!(actual, expected);
        self.s.assert_main_intact();
    }
}
