use super::*;

#[test]
fn private_flow_guards_main_without_progress() {
    let f = Fixture::authorized();
    let a = run(&mut f.engine(CLAIM));
    let wt = checkout(&f, &a);
    let id = a["claim_id"].as_str().unwrap();
    let init = ["init", "--claim", id, "--host", "claude"];
    let err = denied(
        f.engine(&init)
            .env_remove("DELIVER_SESSION_ID")
            .current_dir(&wt),
    );
    assert!(err.contains("claim_session_required"), "{err}");
    let s = run(f
        .engine(&["init", "--claim", id, "--host", "claude"])
        .env("DELIVER_SESSION_ID", "operator")
        .current_dir(&wt));
    assert_eq!(s["step"], "implement");
    let guard = |sid: &str| {
        let mut command = f.engine(&[
            "check-main-checkout",
            "src/widget",
            sid,
            f.0.join("repo").to_str().unwrap(),
        ]);
        command.stdout(Stdio::null()).stderr(Stdio::null());
        command
    };
    assert_eq!(guard("operator").status().unwrap().code(), Some(2));
    assert_eq!(
        guard("operator")
            .env("DELIVER_FLOW_MAX_AGE_SECONDS", "0")
            .status()
            .unwrap()
            .code(),
        Some(2)
    );
    fs::remove_file(wt.join(".agents/deliver/progress.json")).unwrap();
    assert_eq!(guard("operator").status().unwrap().code(), Some(2));
    assert!(guard("unrelated").status().unwrap().success());
    let resume = run(f
        .engine(&["ready", "resume", "--claim", id])
        .env("DELIVER_SESSION_ID", "unrelated"));
    assert_eq!(resume["flow_id"], s["flow_id"]);
    for sid in ["unrelated", ""] {
        let reason = if sid.is_empty() {
            "claim_session_required"
        } else {
            "claim_session_changed"
        };
        let err = denied(
            f.engine(&["init", "--claim", id, "--host", "claude"])
                .env("DELIVER_SESSION_ID", sid)
                .current_dir(&wt),
        );
        assert!(err.contains(reason), "{err}");
        let err = denied(
            action(&f, &wt, &s, &["event", "implement"], "wrong-session")
                .env("DELIVER_SESSION_ID", sid),
        );
        assert!(err.contains(reason), "{err}");
    }
    let unchanged = run(f
        .engine(&["next"])
        .env("DELIVER_SESSION_ID", "operator")
        .current_dir(&wt));
    assert_eq!(unchanged["revision"], s["revision"]);
    assert_eq!(
        guard("operator").env("HOME", &wt).status().unwrap().code(),
        Some(2)
    );
    let dir = fs::read_dir(f.0.join(".config/deliver/ready"))
        .unwrap()
        .next()
        .unwrap()
        .unwrap()
        .path();
    fs::write(dir.join(format!("flow-{id}.json")), b"invalid").unwrap();
    assert_eq!(guard("operator").status().unwrap().code(), Some(2));
}

#[test]
fn sensitive_identifiers_require_human_review() {
    for file in [
        "AuthService.ts",
        "resetPassword2.ts",
        "UserMigrationV2.ts",
        "APIKeyStore.ts",
        "APIKeys.ts",
        "CredentialStore.ts",
        "resetPasswords.ts",
    ] {
        let f = Fixture::authorized();
        let (wt, s) = start(&f);
        fs::create_dir(wt.join("src")).unwrap();
        fs::write(wt.join("src").join(file), "change").unwrap();
        let err = denied(&mut action(&f, &wt, &s, &["event", "implement"], "impl"));
        assert!(
            err.contains("forbidden_or_sensitive_change"),
            "{file}: {err}"
        );
        let status = run(&mut f.engine(&["ready", "status"]));
        assert_eq!(
            status["claims"][s["claim_id"].as_str().unwrap()]["status"],
            "needs-human"
        );
    }
}

#[test]
fn ordinary_identifiers_do_not_trigger_substring_matches() {
    let f = Fixture::authorized();
    let (wt, s) = start(&f);
    fs::create_dir(wt.join("src")).unwrap();
    fs::write(wt.join("src/AuthorKeyboard2.ts"), "change").unwrap();
    let next = run(&mut action(&f, &wt, &s, &["event", "implement"], "impl"));
    assert_eq!(next["step"], "tests");
}
