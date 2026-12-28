//! Replay ci_contract.Flow from a fixed linked checkout. The recorded patches
//! describe setup and Python 2.8 state changes. Native-only cases check the
//! original assertions ("expect"). Only newly appended timestamps vary.
use crate::common::Sandbox;
#[path = "../common/hash.rs"]
mod hash;
#[path = "../recovery/remote.rs"]
mod recovery;
use chrono::DateTime;
use hash::digest;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{collections::BTreeMap, fmt::Write, fs, os::unix::fs::PermissionsExt, path::Path};

fn apply(state: &mut Value, changes: &Value) {
    for (k, v) in changes.as_object().unwrap() {
        match k.as_str() {
            "append" => state["journal"]
                .as_array_mut()
                .unwrap()
                .extend(v.as_array().unwrap().iter().cloned()),
            "replace" => state["journal"][v[0].as_u64().unwrap() as usize] = v[1].clone(),
            _ if v.is_null() => {
                state.as_object_mut().unwrap().remove(k);
            }
            _ => state[k] = v.clone(),
        }
    }
}

fn quote(s: &str) -> String {
    format!("'{}'", s.replace('\'', "'\"'\"'"))
}

// The isolated PATH has no live forge clients. Match argv (including GraphQL)
// and fail both on an unexpected call and on any unconsumed row.
fn forge(s: &Sandbox, rows: &Value, call: &Value) {
    let mut script = String::from(
        r#"#!/bin/sh
set -eu
fail() { echo "$*" > "$HOME/error"; exit 2; }
read -r n < "$HOME/index"
case "$n" in
"#,
    );
    for (i, id) in call["tape"].as_array().unwrap().iter().enumerate() {
        let row = &rows[id.as_u64().unwrap() as usize];
        let args = row[0].as_array().unwrap();
        writeln!(
            script,
            "{i})\nset -- \"${{0##*/}}\" \"$@\"\n[ \"$#\" = {} ] || fail \"$@\"",
            args.len()
        )
        .unwrap();
        for (index, arg) in args.iter().enumerate() {
            writeln!(
                script,
                "[ \"${{{}}}\" = {} ] || fail \"$@\"",
                index + 1,
                quote(arg.as_str().unwrap())
            )
            .unwrap();
        }
        writeln!(script, "echo {} > \"$HOME/index\"", i + 1).unwrap();
        if call["edit"] == true {
            script.push_str("printf 'concurrent edit' > product\n");
        }
        if call["switch"] == true {
            script.push_str("git remote set-url origin other.git\n");
        }
        writeln!(
            script,
            "printf '%s\\n' {}\nprintf '%s\\n' {} >&2\nexit {} ;;",
            quote(&row[1].to_string()),
            quote(row[3].as_str().unwrap()),
            row[2].as_i64().unwrap()
        )
        .unwrap();
    }
    script.push_str("*) fail \"$@\" ;;\nesac\n");
    fs::write(s.root.join("index"), "0\n").unwrap();
    for tool in ["gh", "glab"] {
        let path = s.root.join("tools").join(tool);
        fs::write(&path, &script).unwrap();
        fs::set_permissions(path, fs::Permissions::from_mode(0o700)).unwrap();
    }
}

fn read(path: &Path) -> Value {
    serde_json::from_slice(&fs::read(path).unwrap()).unwrap()
}

fn projections(s: &Sandbox, state: &Value, call: &Value) {
    assert_eq!(read(&s.data.join("progress.json")), call["progress"]);
    let mut files = fs::read_dir(s.main.join(".git/deliver-metrics"))
        .unwrap()
        .map(|p| p.unwrap().path())
        .filter(|p| p.extension().is_some_and(|e| e == "json"));
    let mut metrics = read(&files.next().unwrap());
    assert!(files.next().is_none());
    let rows = state["journal"].as_array().unwrap();
    let time = |r: &Value| DateTime::parse_from_rfc3339(r["at"].as_str().unwrap()).unwrap();
    let mut durations = BTreeMap::new();
    for pair in rows.windows(2) {
        let seconds = (time(&pair[1]) - time(&pair[0]))
            .num_microseconds()
            .unwrap() as f64
            / 1e6;
        *durations
            .entry(pair[0]["next_step"].as_str().unwrap())
            .or_insert(0.0) += seconds;
    }
    let obj = metrics.as_object_mut().unwrap();
    let stages = obj.remove("stage_seconds").unwrap();
    assert_eq!(durations.len(), stages.as_object().unwrap().len());
    let mut total = 0.0;
    for (label, expected) in durations {
        assert!((stages[label].as_f64().unwrap() - expected).abs() < 1e-6);
        if label != "gate_b" {
            total += expected;
        }
    }
    assert!((obj.remove("seconds").unwrap().as_f64().unwrap() - total).abs() < 1e-6);
    assert_eq!(
        DateTime::parse_from_rfc3339(obj.remove("updated").unwrap().as_str().unwrap()).unwrap(),
        time(rows.last().unwrap())
    );
    assert_eq!(metrics, call["metrics"]);
}
fn check(s: &Sandbox, rows: &Value, state: &mut Value, call: &Value) {
    let path = s.data.join("state.json");
    if call["origin"] == true {
        s.git(&["remote", "set-url", "origin", "other.git"]);
    }
    if let Some(text) = call["product"].as_str() {
        fs::write(s.wt.join("product"), text).unwrap();
    }
    if let Some(changes) = call.get("setup") {
        apply(state, changes);
    }
    if call["age"] == true {
        state["journal"].as_array_mut().unwrap().last_mut().unwrap()["evidence"]
            ["candidate_since"] = json!("2020-01-01T00:00:00Z");
    }
    if !path.exists() || call.get("setup").is_some() || call["age"] == true {
        let mut value = state.clone();
        value["checksum"] = json!(digest(state));
        fs::write(&path, value.to_string()).unwrap();
    }
    let before = fs::read(&path).unwrap();
    forge(s, rows, call);
    let args: Vec<_> = call["cmd"]
        .as_array()
        .unwrap()
        .iter()
        .map(|a| a.as_str().unwrap())
        .collect();
    let mut cmd = s.command(&args);
    cmd.env_remove("DELIVER_SESSION_ID");
    if let Some(session) = call["session"].as_str() {
        cmd.env("DELIVER_SESSION_ID", session);
    }
    let before_run: DateTime<chrono::Utc> = std::time::SystemTime::now().into();
    let out = crate::test_bounded::output(&mut cmd, 40);
    assert!(
        !s.root.join("error").exists(),
        "{:?}",
        fs::read_to_string(s.root.join("error"))
    );
    assert_eq!(
        fs::read_to_string(s.root.join("index")).unwrap().trim(),
        call["tape"].as_array().unwrap().len().to_string(),
        "{args:?} {out:?}"
    );
    assert_eq!(
        out.status.code().unwrap(),
        call["exit"].as_i64().unwrap() as i32,
        "{args:?} {out:?}"
    );
    let mut result: Value = serde_json::from_slice(if out.status.success() {
        &out.stdout
    } else {
        &out.stderr
    })
    .unwrap();
    if call["result"].get("task_budget").is_some() {
        let start =
            DateTime::parse_from_rfc3339(state["journal"][0]["at"].as_str().unwrap()).unwrap();
        let now: DateTime<chrono::Utc> = std::time::SystemTime::now().into();
        let seconds = &mut result["task_budget"]["used"]["seconds"];
        assert!((before_run.timestamp() - start.timestamp() - 1
            ..=now.timestamp() - start.timestamp() + 1)
            .contains(&seconds.as_i64().unwrap()));
        *seconds = call["result"]["task_budget"]["used"]["seconds"].clone();
    }
    if let Some(fields) = call["expect"].as_object() {
        for (k, v) in fields {
            assert_eq!(result[k], *v, "{result}");
        }
    } else {
        assert_eq!(result, call["result"]);
    }
    if !out.status.success() || args.contains(&"--dry-run") || call["expect"]["duplicate"] == true {
        assert!(before == fs::read(&path).unwrap(), "unexpected state write");
    }
    if call["edit"] == true {
        assert_eq!(
            fs::read_to_string(s.wt.join("product")).unwrap(),
            "concurrent edit"
        );
    }
    let mut actual = read(&path);
    let checksum = actual.as_object_mut().unwrap().remove("checksum").unwrap();
    assert_eq!(checksum, digest(&actual));
    if call.get("result").is_some() {
        let n = state["journal"].as_array().unwrap().len();
        let mut normalized = actual.clone();
        if let Some(effect) = call.get("effect") {
            apply(state, effect);
            for row in &mut normalized["journal"].as_array_mut().unwrap()[n..] {
                row.as_object_mut().unwrap().remove("at").unwrap();
            }
            projections(s, &actual, call);
        }
        for (k, v) in state.as_object().unwrap() {
            assert_eq!(normalized.get(k), Some(v), "{k}");
        }
        assert_eq!(normalized, *state);
    }
    *state = actual;
    assert_eq!(
        fs::read_to_string(s.main.join("product")).unwrap(),
        "unsaved user edits"
    );
    assert_eq!(
        fs::read_to_string(s.main.join(".gitignore")).unwrap(),
        ".agents/\n"
    );
    assert_eq!(fs::read_dir(&s.main).unwrap().count(), 3);
}

fn checkout() -> Sandbox {
    let s = Sandbox::new();
    fs::write(s.data.join("engine.lock"), "").unwrap();
    let plan = s.data.join("plan.md");
    fs::write(&plan, "approved").unwrap();
    s
}

fn fixture(s: &Sandbox, input: &str) -> Value {
    let plugin = Path::new(env!("CARGO_BIN_EXE_deliver-engine"))
        .canonicalize()
        .unwrap()
        .ancestors()
        .find(|p| p.ends_with("engine-rs"))
        .and_then(Path::parent)
        .map(|p| format!("{}/", p.display()))
        .unwrap_or_default();
    let origin = format!(
        "{:x}",
        Sha256::digest(s.git(&["remote", "get-url", "origin"]))
    );
    let mut data = serde_json::from_str(input).unwrap();
    expand(&mut data, &s.root, Path::new(&plugin), &origin);
    data
}

fn expand(doc: &mut Value, root: &Path, plugin: &Path, origin: &str) {
    match doc {
        Value::Array(values) => values
            .iter_mut()
            .for_each(|v| expand(v, root, plugin, origin)),
        Value::Object(fields) => fields
            .values_mut()
            .for_each(|v| expand(v, root, plugin, origin)),
        Value::String(s) if s == "$ORIGIN" => *doc = json!(origin),
        Value::String(s) => {
            if let Some(p) = s.strip_prefix("$ROOT/") {
                *doc = json!(root.join(p));
            } else if let Some(p) = s.strip_prefix("$PLUGIN/") {
                *doc = json!(plugin.join(p));
            }
        }
        _ => {}
    }
}

#[test]
fn literal_checkout_path() {
    let mut data = json!(["$ROOT/main", "$PLUGIN/work.md", "$ORIGIN"]);
    expand(
        &mut data,
        Path::new(r#"/tmp/"$ORIGIN" $PLUGIN"#),
        Path::new("$ROOT"),
        "remote",
    );
    assert_eq!(
        data,
        json!([r#"/tmp/"$ORIGIN" $PLUGIN/main"#, "$ROOT/work.md", "remote"])
    );
}

fn replay(name: &str, count: usize) {
    let s = checkout();
    let data = fixture(&s, include_str!("../fixtures/ci/flow.json"));
    let mut state = data["base"].clone();
    assert_eq!(s.git(&["rev-parse", "HEAD"]), state["diff_base"]);
    let calls = data["cases"][name].as_array().unwrap();
    assert_eq!(calls.len(), count);
    for call in calls {
        check(&s, &data["rows"], &mut state, call);
    }
}

macro_rules! contract {
    ($name:ident,$n:literal) => {
        #[test]
        fn $name() {
            replay(stringify!($name), $n);
        }
    };
}
contract!(test_changed, 1);
contract!(test_changed_during_action, 1);
contract!(test_check_run_identity, 5);
contract!(test_event, 2);
contract!(test_failed_read, 2);
contract!(test_gitlab, 3);
contract!(test_head, 1);
contract!(test_late_success, 2);
contract!(test_missing_check, 1);
contract!(test_more_than_one_poll, 1);
contract!(test_origin, 1);
contract!(test_origin_after_fix_ci, 4);
contract!(test_origin_before_ci, 5);
contract!(test_origin_during_ci, 1);
contract!(test_pending_decision, 1);
contract!(test_pending_publication, 1);
contract!(test_poll, 2);
contract!(test_pr_checks_exit_codes, 2);
contract!(test_preserve_fix, 2);
contract!(test_quiet_period, 1);
contract!(test_reconcile, 3);
contract!(test_require_approval_history, 2);
contract!(test_require_publication_history, 1);
contract!(test_status_context_identity, 5);
