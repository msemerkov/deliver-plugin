use super::tape::replay;
#[test]
fn test_baseline_skips() {
    replay(
        include_str!("../fixtures/checks/test_baseline_skips.json"),
        "5f1655c37f256804053087c48763f42f7b49fc4d05bcd1d840ba43307531f2c0",
        4,
        &[],
    );
}
#[test]
fn test_command_errors() {
    replay(
        include_str!("../fixtures/checks/test_command_errors.json"),
        "78bf77c7441a5bff66b5a66fd97fcf0bd7c10aa926b4b2e3e2ac655d3f30bc92",
        3,
        &[],
    );
}
#[test]
fn test_conflicting_junit() {
    replay(
        include_str!("../fixtures/checks/test_conflicting_junit.json"),
        "519255ee0e3a4a0f67a1202b5a0dbaf25a025b0f2b7c0cf0c1c538f18b3bc635",
        4,
        &[
            "invalid_report",
            "invalid_report",
            "invalid_report",
            "import_error",
        ],
    );
}
#[test]
fn test_coverage_retry() {
    replay(
        include_str!("../fixtures/checks/test_coverage_retry.json"),
        "cc1f8c04948cb6e8892a2afe85e9566d7a9b510b1477e6d4e6de8696a95d07f1",
        7,
        &[],
    );
}
#[test]
fn test_inventory_survives_invalidation() {
    replay(
        include_str!("../fixtures/checks/test_inventory_survives_invalidation.json"),
        "d67bd646a59a03543742d7409d6787dd98d7e658cf1b3af7935a32b0a24b007d",
        4,
        &["inventory_mismatch"],
    );
}
#[test]
fn test_jest() {
    replay(
        include_str!("../fixtures/checks/test_jest.json"),
        "e9ead2e5401160fc0d4e77b605bea2603af29d92bc5c6c44709c2685e730de2d",
        4,
        &["target_path_mismatch"],
    );
}
#[test]
fn test_native_recheck() {
    replay(
        include_str!("../fixtures/checks/test_native_recheck.json"),
        "ab773e505b78210b546055197515dd4d05298c5639aa9cc3f4171830d8e4cc40",
        4,
        &[],
    );
}
#[test]
fn test_output() {
    replay(
        include_str!("../fixtures/checks/test_output.json"),
        "d8ac447bbb22c81bb4cb80e2bf5071d22f2dfb8c55c65bd058d599874d2de506",
        3,
        &[],
    );
}
#[test]
fn test_pytest() {
    replay(
        include_str!("../fixtures/checks/test_pytest.json"),
        "5a50ebb14684b1b9b035e1cadf558cee90e629856949a61903112cda722a1c43",
        5,
        &["invalid_report"],
    );
}
#[test]
fn test_run_replay() {
    replay(
        include_str!("../fixtures/checks/test_run_replay.json"),
        "e024a8c5576b20b4b44e5ca3930be91d2c788b9366445b9a7ab79415ffe250d8",
        8,
        &[],
    );
}
#[test]
fn test_targeted() {
    replay(
        include_str!("../fixtures/checks/test_targeted.json"),
        "db010651a59236ff8cf8d21bedf2638537424aa5ed08e4f7b469d1740e07dabf",
        4,
        &[],
    );
}
#[test]
fn test_timeout() {
    replay(
        include_str!("../fixtures/checks/test_timeout.json"),
        "9fd2a4697bb25b60ca05209a5302d52dc4928bab3bd9e7cce0e3b94fd4d79961",
        3,
        &[],
    );
}
