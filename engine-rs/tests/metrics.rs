//! metrics_contract.py with frozen deliver--v2.8.0 CLI answers.
//! Projection runs in the binary's test harness against the same reference.

mod common;
#[path = "metrics/audit.rs"]
mod metrics_audit;
#[path = "metrics/reports.rs"]
mod metrics_reports;
#[path = "common/bounded.rs"]
mod test_bounded;

use common::Sandbox;
use serde_json::Value;
use std::fs;

fn write(s: &Sandbox, name: &str, rows: &[Value]) {
    let bytes = rows.iter().map(|v| format!("{v}\n")).collect::<String>();
    fs::write(s.wt.join(name), bytes).unwrap();
}

fn run(s: &Sandbox, args: &[&str], error: Option<&str>) -> Value {
    let out = test_bounded::output(s.command(&["metrics"]).args(args), 10);
    if let Some(reason) = error {
        assert_eq!(out.status.code(), Some(2), "{args:?} {out:?}");
        assert!(out.stdout.is_empty(), "{out:?}");
        assert!(
            String::from_utf8_lossy(&out.stderr).contains(reason),
            "{reason} {out:?}"
        );
        return Value::Null;
    }
    assert!(
        out.status.success() && out.stderr.is_empty(),
        "{args:?} {out:?}"
    );
    serde_json::from_slice(&out.stdout).unwrap()
}

fn compare(s: &Sandbox, args: &[&str], name: &str, index: usize) -> Value {
    let expected: Value =
        serde_json::from_str(include_str!("fixtures/metrics/answers.json")).unwrap();
    let result = run(s, args, None);
    assert!(result.is_object());
    assert_eq!(result, expected[name][index], "{name} {index}");
    result
}

fn reject(s: &Sandbox, args: &[&str], reason: &str) {
    run(s, args, Some(reason));
}

#[test]
fn duplicate_period_bounds() {
    let s = Sandbox::new();
    for flag in ["--since", "--until"] {
        let first = format!("{flag}=2026-01-01");
        let second = format!("{flag}=2026-01-02");
        let date = "2026-01-01";
        reject(&s, &[flag, date, flag, date], "invalid argument");
        reject(&s, &[&first, &second], "invalid argument");
        reject(&s, &[flag, date, &second], "invalid argument");
        reject(&s, &[&first, flag, "2026-01-02"], "invalid argument");
    }
    compare(
        &s,
        &["--since=2026-01-01", "--until", "2026-01-02"],
        "empty",
        0,
    );
}
