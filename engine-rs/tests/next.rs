//! Replay every successful next/--compact call intercepted by next_contract.py.
//! Transitions are data. Only the native reader and local Git are invoked.
#![cfg(not(feature = "legacy-compat"))]
mod common;
#[path = "common/hash.rs"]
mod hash;
#[path = "common/inventory.rs"]
mod snapshot;
#[path = "common/bounded.rs"]
mod test_bounded;

use chrono::{DateTime, SecondsFormat, Utc};
use common::Sandbox;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs,
    os::unix::fs::PermissionsExt,
    path::{Component, Path},
    time::SystemTime,
};

fn now() -> DateTime<Utc> {
    SystemTime::now().into()
}

fn rollout(name: &str) -> bool {
    matches!(
        name,
        "root" | "root-worker" | "root-guardian" | "other" | "other-worker" | "other-guardian"
    )
}

fn register_codex(s: &Sandbox) {
    let exe = Path::new(env!("CARGO_BIN_EXE_deliver-engine"))
        .canonicalize()
        .unwrap();
    let path = exe.to_str().unwrap();
    let quoted = if path
        .bytes()
        .all(|c| c.is_ascii_alphanumeric() || b"_@%+=:,./-".contains(&c))
    {
        path.to_owned()
    } else {
        format!("'{}'", path.replace('\'', "'\"'\"'"))
    };
    let command = format!("{quoted} chat-gate codex");
    let hooks =
        json!({"hooks":{"UserPromptSubmit":[{"hooks":[{"type":"command","command":command}]}]}});
    fs::create_dir(s.root.join(".codex")).unwrap();
    fs::write(s.root.join(".codex/hooks.json"), hooks.to_string()).unwrap();
}

fn prepare(s: &Sandbox, frame: &Value, state: &mut Value, expected: &mut Value) {
    let stamp = now().to_rfc3339_opts(SecondsFormat::Micros, false);
    for (name, data) in frame["files"].as_object().unwrap() {
        let path = Path::new(name);
        assert!(path.starts_with("worktree") || name == "main/product" || rollout(name));
        assert!(path
            .components()
            .all(|part| matches!(part, Component::Normal(c) if c != ".git")));
        let file = s.root.join(path);
        fs::create_dir_all(file.parent().unwrap()).unwrap();
        let content = if name == "worktree/.agents/deliver/budget-usage.json" {
            let mut manifest = data.clone();
            for item in manifest["rollouts"].as_array_mut().unwrap() {
                let name = item.as_str().unwrap().strip_prefix("$ROOT/").unwrap();
                assert!(rollout(name));
                *item = json!(s.root.join(name));
            }
            if manifest["measured_at"] == "$NOW" {
                manifest["measured_at"] = json!(stamp);
            }
            manifest.to_string()
        } else {
            data.as_str().unwrap().to_owned()
        };
        fs::write(&file, content).unwrap();
        fs::set_permissions(&file, fs::Permissions::from_mode(0o644)).unwrap();
    }
    if expected["task_budget"]["measured_at"] == "$NOW" {
        expected["task_budget"]["measured_at"] = json!(stamp);
    }
    if frame["codex"] == true {
        register_codex(s);
    }
    if s.wt.join(".github").exists() {
        s.git(&["add", ".github", ".gitlab-ci.yml"]);
        s.git(&["commit", "-qm", "policy"]);
    }
    // The oracle had already examined this checkout before the reader ran.
    // Finish any Git stat refresh due to writing/chmodding fixture files now.
    s.git(&["status", "--porcelain", "--untracked-files=no"]);
    assert_eq!(s.git(&["rev-parse", "HEAD"]), frame["head"]);
    if frame["origin"] != "$ROOT/origin.git" {
        let origin = frame["origin"].as_str().unwrap();
        assert!(origin.starts_with("https://example.invalid/team/"));
        s.git(&["remote", "set-url", "origin", origin]);
    }
    state["main"] = json!(s.main);
    state["worktree"] = json!(s.wt);
    if state["config"]["task_budget"]["seconds"] == 1 {
        state["journal"][0]["at"] = json!("2020-01-01T00:00:00Z");
    }
}

fn bind(s: &Sandbox, state: &mut Value, expected: &mut Value) {
    if expected["chat_binding"] != "$BINDING" {
        return;
    }
    // Reproduce 2.8 decisions._gate_fields with this sandbox's absolute paths.
    let mut fields: Vec<_> = [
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
    .map(|k| state[*k].clone())
    .collect();
    if let Some(plan) = expected.get_mut("publication_plan") {
        // The policy case uses a private bare remote. Update both the original
        // approval and the displayed plan after moving it to a new checkout.
        if s.wt.join(".github/deliver.json").is_file() {
            let mut sealed = plan.clone();
            sealed["mode"] = json!("auto");
            assert_eq!(
                state["journal"][4]["evidence"]["plan_hash"],
                hash::digest(&sealed)
            );
            plan["origin_hash"] = json!(format!(
                "{:x}",
                Sha256::digest(s.root.join("origin.git").to_str().unwrap().as_bytes())
            ));
            sealed["origin_hash"] = plan["origin_hash"].clone();
            state["journal"][4]["evidence"]["plan_hash"] = json!(hash::digest(&sealed));
        }
        fields.push(plan.clone());
    }
    expected["chat_binding"] = json!(hash::digest(&json!([s.main, s.wt, fields])));
}

fn check(frame: &Value) {
    let s = Sandbox::new();
    let mut state = frame["state"].clone();
    let mut expected = frame["expected"].clone();
    prepare(&s, frame, &mut state, &mut expected);
    bind(&s, &mut state, &mut expected);
    state["checksum"] = json!(hash::digest(&state));
    fs::write(s.data.join("state.json"), state.to_string()).unwrap();
    let binary = Path::new(env!("CARGO_BIN_EXE_deliver-engine"))
        .canonicalize()
        .unwrap();
    let plugin = binary
        .ancestors()
        .find(|p| p.ends_with("engine-rs"))
        .and_then(Path::parent)
        .unwrap_or(Path::new(""));
    let relative = expected["instructions"]["path"]
        .as_str()
        .unwrap()
        .strip_prefix("$PLUGIN/")
        .unwrap();
    expected["instructions"]["path"] = json!(plugin.join(relative));
    let args: Vec<_> = frame["args"]
        .as_array()
        .unwrap()
        .iter()
        .map(|a| a.as_str().unwrap())
        .collect();
    assert!(matches!(
        args.as_slice(),
        ["next"] | ["next", "--compact"] | ["--compact", "next"]
    ));
    let mut cmd = s.command(&args);
    cmd.env_remove("DELIVER_SESSION_ID");
    for (name, value) in frame["env"].as_object().unwrap() {
        assert!(matches!(
            name.as_str(),
            "DELIVER_SESSION_ID" | "CODEX_THREAD_ID"
        ));
        cmd.env(name, value.as_str().unwrap());
    }
    let before = snapshot::inventory(&s.root);
    let start = now();
    let out = test_bounded::output(&mut cmd, 30);
    let end = now();
    assert_eq!(before, snapshot::inventory(&s.root));
    assert!(out.status.success() && out.stderr.is_empty(), "{out:?}");
    let actual: Value = serde_json::from_slice(&out.stdout).unwrap();
    if expected["task_budget"]["used"]["seconds"] == "$ELAPSED" {
        let init = DateTime::parse_from_rfc3339(state["journal"][0]["at"].as_str().unwrap())
            .unwrap()
            .with_timezone(&Utc);
        let elapsed = actual["task_budget"]["used"]["seconds"].as_i64().unwrap();
        let min = (start - init).num_seconds().max(0);
        let max = (end - init).num_seconds().max(0);
        assert!((min..=max + 1).contains(&elapsed));
        expected["task_budget"]["used"]["seconds"] = json!(elapsed);
    }
    assert_eq!(actual, expected);
}

fn replay(data: &str, case: &str, n: usize) {
    let cases: Value = serde_json::from_str(data).unwrap();
    let frames = cases[case].as_array().unwrap();
    assert_eq!(frames.len(), n);
    let mut frame = json!({});
    for entry in frames {
        for k in ["state", "expected", "files"] {
            if let Some(v) = entry.get(k) {
                frame[k] = v.clone();
            }
        }
        for k in ["args", "env", "codex", "origin", "head"] {
            frame[k] = entry[k].clone();
        }
        check(&frame);
    }
}

mod next {
    use super::replay;

    macro_rules! suite {
        ($group:ident, $($method:ident: $n:literal),+ $(,)?) => {
            mod $group {
                const DATA: &str = include_str!(concat!("fixtures/next/", stringify!($group), ".json"));
                $(
                    #[test]
                    fn $method() {
                        super::replay(DATA, stringify!($method), $n);
                    }
                )+
            }
        };
    }

    suite!(budget,
        test_bad_samples_and_unrelated_usage: 2,
        test_cost: 1,
        test_missing_cost_pauses: 1,
        test_resume_new_metered_session_before_review_main: 2,
        test_resume_requires_sessions_even_before_first_checkpoint: 1,
        test_review_and_extension: 2,
        test_seconds: 1,
        test_usage_regression: 2,
    );
    suite!(chat,
        test_auto_plan: 2,
        test_codex_registration: 2,
        test_gate: 2,
        test_interactive_gate: 1,
        test_optional_order_and_required_artifact: 1,
        test_policy_and_workflows: 1,
    );
    suite!(evidence,
        test_artifacts: 2,
        test_handoff_gate_consistent: 1,
        test_log_drift_blocks_approval: 2,
        test_missing_review_and_stale_tree: 1,
        test_resume_and_read_only: 1,
    );
    suite!(guidance,
        test_budget_unknown_and_reached: 5,
        test_compact_redacts_pending_intent: 1,
        test_missing_ci_observation: 4,
        test_red_retry_and_expiry: 5,
        test_stale_gate: 8,
        test_untrusted_attempt_cannot_supply_hints: 1,
    );
}
