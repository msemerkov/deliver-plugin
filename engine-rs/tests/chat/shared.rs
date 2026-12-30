use super::{binary, invoke, Sandbox};
use chrono::{DateTime, Utc};
use serde_json::{json, Value};
use std::{
    fs,
    io::Write,
    os::unix::fs::PermissionsExt,
    path::{Path, PathBuf},
    time::SystemTime,
};

pub struct Gate {
    pub s: Sandbox,
    pub view: Value,
    pub host: &'static str,
    pub sid: String,
    pub path: PathBuf,
    pub hooks: PathBuf,
}

impl Gate {
    pub fn start(host: &'static str, sid: String, options: Value) -> Self {
        let s = Sandbox::new();
        let path = s.data.join("state.json");
        let hooks = s.root.join(".codex/hooks.json");
        let mut t = Self {
            s,
            view: Value::Null,
            host,
            sid,
            path,
            hooks,
        };
        if host == "codex" {
            fs::create_dir(t.hooks.parent().unwrap()).unwrap();
            t.register(&binary(), false);
        }
        let mut config = json!({"product":["product"],"tests":["test.py"],"test":["true"],"notifications":false,"terminal_only":false});
        config
            .as_object_mut()
            .unwrap()
            .extend(options.as_object().unwrap().clone());
        fs::write(t.s.data.join("config.json"), config.to_string()).unwrap();
        let mut next = invoke(
            &t,
            &[
                "init",
                "--host",
                host,
                "--config",
                ".agents/deliver/config.json",
                "--base",
                "main",
                "--forge",
                "github",
                "--diff-base",
                "main",
                "--route",
                "light",
                "--data-class",
                "fixture",
            ],
        );
        fs::write(t.s.wt.join("product"), "updated").unwrap();
        for kind in ["implement", "tests", "green", "review"] {
            if kind == "review" {
                let role = "deliver-correctness-reviewer";
                let mut report = next["report_fields"].clone();
                report["reviewer"] = json!(role);
                report["verdict"] = json!("NO_OBJECTIONS");
                report["issues"] = json!([]);
                let path = Path::new(next["reports"][role].as_str().unwrap());
                assert!(
                    path.starts_with(".agents/deliver/reports")
                        && path
                            .components()
                            .all(|c| matches!(c, std::path::Component::Normal(_)))
                );
                fs::write(t.s.wt.join(path), report.to_string()).unwrap();
            }
            next = invoke(
                &t,
                &[
                    "event",
                    kind,
                    "--rev",
                    &next["revision"].to_string(),
                    "--id",
                    kind,
                    "--flow",
                    next["flow_id"].as_str().unwrap_or_else(|| panic!("{next}")),
                ],
            );
        }
        assert_eq!(next["step"], "gate_b", "{next}");
        t.view = next;
        t
    }
    pub fn register(&self, exe: &Path, mixed: bool) {
        let raw = exe.to_str().unwrap();
        let cmd = if raw
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_@%+=:,./-".contains(&b))
        {
            raw.to_owned()
        } else {
            format!("'{}'", raw.replace('\'', "'\"'\"'"))
        };
        let mut groups =
            vec![json!({"hooks":[{"type":"command","command":format!("{cmd} chat-gate codex")}]})];
        if mixed {
            groups.push(json!({"hooks":[{"type":"command","command":"python3 -I '/old plugin/hooks/chat-gate.py' codex"}]}));
        }
        fs::write(
            &self.hooks,
            json!({"hooks":{"UserPromptSubmit":groups}}).to_string(),
        )
        .unwrap();
    }
    pub fn raw(&self) -> Vec<u8> {
        fs::read(&self.path).unwrap()
    }
    pub fn record(&self, message: &str, lang: &str) -> PathBuf {
        let now = DateTime::<Utc>::from(SystemTime::now()).to_rfc3339();
        let mut rows = vec![];
        let question = if lang.is_empty() {
            None
        } else {
            Some(self.view["chat_prompts"][lang].as_str().unwrap_or(lang))
        };
        let path = if self.host == "claude" {
            let turn = |role: &str, content: Value| json!({"type":role,"timestamp":now,"sessionId":self.sid,"cwd":self.s.main,"message":{"role":role,"content":content}});
            if let Some(q) = question {
                rows.push(turn(
                    "user",
                    json!([{"type":"tool_result","content":self.view.to_string()}]),
                ));
                rows.push(turn("assistant", json!([{"type":"text","text":q}])));
            }
            rows.push(turn("user", json!(message)));
            self.s
                .root
                .join(format!(".claude/projects/demo/{}.jsonl", self.sid))
        } else {
            let item =
                |payload: Value| json!({"type":"response_item","timestamp":now,"payload":payload});
            rows.push(json!({"type":"session_meta","payload":{"id":self.sid,"cwd":self.s.main}}));
            if let Some(q) = question {
                rows.push(item(
                    json!({"type":"function_call_output","output":self.view.to_string()}),
                ));
                rows.push(item(json!({"type":"message","role":"assistant","content":[{"type":"output_text","text":q}]})));
            }
            rows.push(json!({"type":"turn_context","payload":{"turn_id":"turn-1"}}));
            rows.push(item(json!({"type":"message","role":"user","content":[{"type":"input_text","text":message}]})));
            self.s.root.join(format!(
                ".codex/sessions/2026/01/01/rollout-demo-{}.jsonl",
                self.sid
            ))
        };
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        let mut f = fs::OpenOptions::new()
            .append(true)
            .create(true)
            .open(&path)
            .unwrap();
        f.set_permissions(fs::Permissions::from_mode(0o600))
            .unwrap();
        for row in rows {
            writeln!(f, "{row}").unwrap();
        }
        path
    }
}
