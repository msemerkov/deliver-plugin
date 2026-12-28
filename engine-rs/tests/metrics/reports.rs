use super::{compare, reject, test_bounded, write, Sandbox};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{fs, os::unix::fs::symlink, path::PathBuf};

fn key(flow: &str) -> String {
    format!("{:x}", Sha256::digest(flow.as_bytes()))
}

fn sample() -> Value {
    serde_json::from_str(include_str!("../fixtures/metrics/row.json")).unwrap()
}

fn record(s: &Sandbox, flow: &str, row: Value) -> PathBuf {
    let dir = PathBuf::from(s.git(&["rev-parse", "--git-common-dir"])).join("deliver-metrics");
    assert_eq!(dir, s.main.join(".git/deliver-metrics"));
    fs::create_dir_all(&dir).unwrap();
    let path = dir.join(format!("{}.json", key(flow)));
    fs::write(&path, row.to_string()).unwrap();
    path
}

#[test]
fn empty() {
    assert_eq!(
        compare(&Sandbox::new(), &[], "empty", 0)["groups"],
        json!([])
    );
}

#[test]
fn summary() {
    let s = Sandbox::new();
    for i in 1..=20 {
        let mut row = sample();
        row["seconds"] = json!(f64::from(i));
        row["stage_seconds"]["publish"] = row["seconds"].clone();
        row["updated"] = json!(format!("2026-01-01T10:01:{i:02}+00:00"));
        if i <= 2 {
            row["failures"] = json!({"check_failed":i});
        }
        record(&s, &i.to_string(), row);
    }
    let mut open = sample();
    open["status"] = json!("open");
    record(&s, "open", open);
    let mut live = sample();
    live["data_class"] = json!("live");
    record(&s, "live", live);
    write(
        &s,
        "data",
        &[json!({(key("1")):{
            "manual_interventions":2,"attempts":4,"recoveries":3,"expected_match":1,"tokens":123,
            "cost_usd":1.25,"clean":4,"false_objections":1,"defects":3,"missed":2,"lost_edits":1
        }})],
    );
    let report = compare(
        &s,
        &[
            "--labels",
            "data",
            "--since=2026-01-01T11:00:00+01:00",
            "--until",
            "2026-01-02",
        ],
        "summary",
        0,
    );
    let group = &report["groups"][0];
    assert_eq!(group["seconds"]["p95"].as_f64(), Some(19.0));
    assert_eq!(
        group["recurring_failures"],
        json!({"check_failed":{"events":3,"flows":2}})
    );
    assert!(!report.to_string().contains("private"));
    assert_eq!(
        compare(&s, &["--until", "2026-01-01T10:00:00Z"], "summary", 1)["groups"],
        json!([])
    );
}

#[test]
fn read_only() {
    let s = Sandbox::new();
    let source = record(&s, "one", sample());
    let before = fs::read(&source).unwrap();
    compare(&s, &[], "read_only", 0);
    assert_eq!(fs::read(&source).unwrap(), before);
    let link = source.with_file_name("other.json");
    symlink(&source, &link).unwrap();
    let out = test_bounded::output(&mut s.command(&["metrics"]), 10);
    assert_eq!(out.status.code(), Some(2));
    assert!(out.stdout.is_empty());
    assert_eq!(fs::read_link(link).unwrap(), source);
    assert_eq!(fs::read(&source).unwrap(), before);
}

#[test]
fn separate_failure_groups() {
    let s = Sandbox::new();
    for (flow, source) in [("one", "live"), ("two", "fixture")] {
        let mut row = sample();
        row["data_class"] = json!(source);
        row["failures"] = json!({"ci_code":3});
        record(&s, flow, row);
    }
    let report = compare(&s, &[], "separate_failure_groups", 0);
    let groups = report["groups"].as_array().unwrap();
    assert_eq!(groups.len(), 2);
    for group in groups {
        assert_eq!(group["recurring_failures"], json!({}));
        assert_eq!(group["failure_counts"], json!({"ci_code":3}));
    }
}

#[test]
fn invalid_labels() {
    let s = Sandbox::new();
    record(&s, "one", sample());
    for (label, reason) in [
        (json!({"recoveries":1}), "invalid recoveries/attempts"),
        (json!({"tokens":true}), "invalid label value"),
        (
            json!({"intervention":0,"manual_interventions":1}),
            "conflicting intervention",
        ),
        (json!({"tokens":2.1}), "integer count required"),
        (json!({"reason":"secret"}), "unknown label"),
        (json!({"expected_match":2}), "expected 0 or 1"),
    ] {
        write(&s, "data", &[json!({(key("one")):label})]);
        reject(&s, &["--labels", "data"], reason);
    }
}

#[test]
fn deltas() {
    let s = Sandbox::new();
    record(&s, "one", sample());
    let a = json!({"flow_id":"one","event_id":"a","at":"2026-01-01T10:00:00Z","tokens":17,"cost_usd":0.25});
    let b = json!({"flow_id":"one","event_id":"b","at":"2026-01-01T10:01:10Z","tokens":4});
    write(&s, "data", &[a.clone(), b, a.clone()]);
    let args = &["--usage", "data"];
    let result = compare(&s, args, "deltas", 0);
    let group = &result["groups"][0];
    assert_eq!(group["tokens"]["mean"].as_f64(), Some(21.0));
    assert_eq!(group["cost_usd"]["n"], 0);
    for (key, value, reason) in [
        ("tokens", json!(4), "conflicting usage event"),
        ("at", json!("2025-01-01"), "outside flow window"),
        ("flow_id", json!("unknown"), "unknown flow"),
        ("event_id", json!(""), "invalid usage identity"),
    ] {
        let mut changed = a.clone();
        changed[key] = value;
        write(&s, "data", &[a.clone(), changed]);
        reject(&s, args, reason);
    }
}

#[test]
fn counters() {
    let s = Sandbox::new();
    record(&s, "one", sample());
    let meta = json!({"type":"session_meta","payload":{"id":"private"}});
    let counter = |t: &str, n: u32| {
        json!({"type":"event_msg","timestamp":format!("2026-01-01T10:{t}Z"),
        "payload":{"type":"token_count","info":{"total_token_usage":{"total_tokens":n}}}})
    };
    let a = counter("00:00", 30);
    let b = counter("01:10", 80);
    let args: &[&str] = &["--codex-rollout", "data"];
    write(
        &s,
        "data",
        &[meta.clone(), a.clone(), b.clone(), counter("01:11", 500)],
    );
    assert_eq!(
        compare(&s, args, "counters", 0)["groups"][0]["tokens"]["mean"].as_f64(),
        Some(50.0)
    );
    write(&s, "labels", &[json!({(key("one")):{"tokens":2}})]);
    reject(
        &s,
        &[args, &["--labels", "labels"]].concat(),
        "ambiguous usage sources",
    );
    write(
        &s,
        "labels",
        &[json!({"flow_id":"one","event_id":"a","tokens":30,"at":a["timestamp"]})],
    );
    reject(
        &s,
        &[args, &["--usage", "labels"]].concat(),
        "ambiguous token sources",
    );
    write(&s, "data", &[meta.clone(), b.clone()]);
    assert_eq!(
        compare(&s, args, "counters", 1)["groups"][0]["tokens"]["n"],
        0
    );
    write(&s, "data", &[meta.clone(), b.clone(), a.clone()]);
    reject(&s, args, "unordered Codex counters");
    write(&s, "data", &[meta.clone(), a.clone(), counter("00:02", 1)]);
    reject(&s, args, "counter reset");
    write(&s, "data", &[meta, a, b]);
    record(&s, "two", sample());
    reject(&s, args, "overlapping Codex flows");
}
