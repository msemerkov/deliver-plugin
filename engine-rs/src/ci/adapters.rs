//! Frozen Python 2.8 observations, including failed queries and every subtest.
//! Compare the whole observation and the exact ordered sequence of read requests.
use super::play;
use chrono::{DateTime, Utc};
use serde_json::{json, Value};
use std::{sync::LazyLock, time::SystemTime};

static RECORDS: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../../tests/fixtures/ci/adapters.json")).unwrap()
});

fn expand(key: &Value) -> Value {
    let mut row = RECORDS["rows"][key.as_str().unwrap()].clone();
    // Compact runs of equivalent GitLab jobs and pipelines on full pages.
    if let Some(ids) = row["ids"].as_array() {
        let data: Vec<_> = ids
            .iter()
            .map(|id| {
                let mut item = row["template"].clone();
                item["id"] = id.clone();
                item
            })
            .collect();
        row["data"] = json!(data);
    }
    assert!(row.get("data").is_some() ^ row.get("error").is_some());
    row
}

fn verify(name: &str, count: usize) {
    let rows = RECORDS["cases"][name].as_array().unwrap();
    assert_eq!(rows.len(), count);
    for (index, case) in rows.iter().enumerate() {
        let now = DateTime::<Utc>::from(SystemTime::now());
        let mut state = case["state"].clone();
        let mut expected = case["expected"].clone();
        if expected["Ok"]["candidate_since"] == "$now" {
            let evidence =
                &mut state["journal"].as_array_mut().unwrap().last_mut().unwrap()["evidence"];
            assert_eq!(evidence["candidate_since"], "$now");
            evidence["candidate_since"] = json!(crate::budget::iso(now));
            expected["Ok"]["candidate_since"] = evidence["candidate_since"].clone();
        }
        let tape: Vec<_> = case["tape"]
            .as_array()
            .unwrap()
            .iter()
            .map(expand)
            .collect();
        let actual = json!(play(&json!({"state":state,"tape":tape})));
        if expected["Ok"]["candidate_since"] == "$new" {
            let timestamp = &actual["Ok"]["candidate_since"];
            let instant = DateTime::parse_from_rfc3339(timestamp.as_str().unwrap()).unwrap();
            assert!(instant.signed_duration_since(now).num_milliseconds().abs() < 10_000);
            expected["Ok"]["candidate_since"] = timestamp.clone();
        }
        assert_eq!(expected, actual, "{name} observation {index}");
    }
}

#[test]
fn test_fail_closed() {
    verify("test_fail_closed", 1);
    for config in [
        json!({"required_checks":"lint"}),
        json!({"required_checks":["","ok"]}),
        json!({"failure_checks":{"lint":"guess"}}),
    ] {
        assert!(crate::config::ci(&config).is_err());
    }
}

macro_rules! cases {
    ($($name:ident => $count:literal,)+) => {
        $(#[test] fn $name(){ verify(stringify!($name),$count); })+
    };
}
cases! {
    test_different_start_dates_do_not_supersede_manual_cancel => 1,
    test_external_check_appearing_after_rollup => 1,
    test_external_failure_still_blocks_merged_pr => 1,
    test_failed_checks_query_does_not_confirm_ci => 1,
    test_head_changed_during_resolution => 1,
    test_mandatory_context_still_required => 1,
    test_no_proof_or_manual_cancellation => 2,
    test_other_sha_cannot_replace => 1,
    test_real_cancellation_without_replacement => 1,
    test_real_failure_cannot_be_overridden_by_older_success => 1,
    test_real_failure_in_winning_run => 1,
    test_running_replacement_is_not_done => 1,
    test_tpl007_concurrent_cancellation => 2,
    test_unrelated_or_incomplete_pr_checks_cannot_replace => 2,
    test_check_run_without_identity_fields_matches_oracle => 2,
    test_diagnose_explicit_evidence_only => 6,
    test_require_union_and_pinned_app => 4,
    test_unprotected_repo_waits_for_stable_set => 4,
    test_api_loss_or_drift_during_job_lookup => 3,
    test_failed_or_stale_pipeline => 2,
    test_incomplete_or_stale_response => 9,
    test_job_retry_during_observation => 1,
    test_missing_target_branch => 1,
    test_mr_reports_new_head_pipeline => 1,
    test_new_pipeline_during_last_job_read => 1,
    test_no_requirements => 1,
    test_pages => 2,
    test_pipeline_success_is_not_job_success => 7,
    test_repeated_page_and_truncation => 2,
    test_retry_uses_current_jobs => 3,
}
