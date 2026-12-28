use super::*;
use std::os::unix::io::AsRawFd;

#[test]
fn change_during_prompt() {
    let c = Case::new("base");
    let before = fs::read(&c.path).unwrap();
    for path in [&c.user, &c.s.wt.join("product"), &c.s.data.join("plan.md")] {
        let original = fs::read(path).unwrap();
        let p = c.prompt(&c.main());
        write(path, "late edit");
        p.confirm(Some("main_preview_changed"));
        assert_eq!(fs::read(&c.path).unwrap(), before);
        assert_eq!(fs::read(path).unwrap(), b"late edit");
        write(path, original);
    }
}
#[test]
fn concurrent_review() {
    let c = Case::new("base");
    let args = c.main();
    let first = c.prompt(&args);
    let second = c.prompt(&args);
    assert_eq!(first.challenge, second.challenge);
    let reject = second.challenge.replace("approve", "reject");
    second.reply(&reject, None);
    let saved = fs::read(&c.path).unwrap();
    first.confirm(Some("main_preview_changed"));
    assert_eq!(fs::read(&c.path).unwrap(), saved);
    assert_eq!(c.state()["revision"], 1);
}
#[test]
fn extension_invalidates_open_review() {
    let c = Case::new("base");
    c.configure(json!({"review_cycles":1}), true);
    let first = c.prompt(&c.main());
    c.prompt(&c.extend(json!({"review_cycles":2})))
        .confirm(None);
    let saved = fs::read(&c.path).unwrap();
    first.confirm(Some("main_preview_changed"));
    assert_eq!(fs::read(&c.path).unwrap(), saved);
    assert_eq!(c.state()["revision"], 0);
}
#[test]
fn extension_lock_and_external_change() {
    let c = Case::new("base");
    c.configure(json!({"seconds":100}), false);
    let p = c.prompt(&c.extend(json!({"seconds":200})));
    let file = fs::File::open(c.s.data.join("engine.lock")).unwrap();
    // SAFETY: file owns the descriptor and the nonblocking call borrows it.
    assert_eq!(
        unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) },
        -1
    );
    assert_eq!(
        std::io::Error::last_os_error().kind(),
        std::io::ErrorKind::WouldBlock
    );
    let mut st = c.state();
    st["session_id"] = json!("different");
    c.save(st);
    let saved = fs::read(&c.path).unwrap();
    p.confirm(Some("stale_budget_request"));
    assert_eq!(fs::read(&c.path).unwrap(), saved);
}
#[test]
fn budget_changes_during_prompt() {
    let c = Case::new("metered");
    let mut old = c.state();
    old["config"]["task_budget"] = json!({"cost_usd":1});
    old["config"]["main_checkout"] = json!("interactive");
    c.save(old.clone());
    let mut usage = c.usage();
    let log = fs::read_to_string(c.s.root.join("root")).unwrap();
    let mut records = log.lines();
    let meta = records.next().unwrap();
    let mut entry: Value = serde_json::from_str(records.next().unwrap()).unwrap();
    entry["payload"]["response_id"] = json!("later");
    let file = c.s.root.join("extra");
    fs::write(&file, format!("{meta}\n{entry}\n")).unwrap();
    let p = c.prompt(&c.main());
    usage["rollouts"].as_array_mut().unwrap().push(json!(file));
    usage["cost_usd"]["later"] = json!(3);
    fs::write(c.s.data.join("budget-usage.json"), usage.to_string()).unwrap();
    p.confirm(Some("task_budget_paused"));
    let after = c.state();
    assert_eq!(after["revision"], 0);
    assert_eq!(after["main_before"], old["main_before"]);
    assert!(after["budget_sample"]["cost_usd"].as_f64().unwrap() > 1.);
}
#[test]
fn interrupted_prompt() {
    let c = Case::new("base");
    c.configure(json!({"seconds":100}), true);
    let before = fs::read(&c.path).unwrap();
    for args in [c.main(), c.extend(json!({"seconds":200}))] {
        drop(c.prompt(&args));
        assert_eq!(fs::read(&c.path).unwrap(), before);
    }
    c.decide("after_interrupt");
}
