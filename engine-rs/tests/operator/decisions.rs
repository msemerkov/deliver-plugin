use super::*;
#[test]
fn terminal_required() {
    let c = Case::new("base");
    c.configure(json!({"review_cycles":1}), true);
    c.denied(&c.main(), "operator_terminal_required");
    c.denied(
        &c.extend(json!({"review_cycles":2})),
        "operator_terminal_required",
    );
}
#[test]
fn accept() {
    let c = Case::new("base");
    write(&c.s.wt.join("product"), "pending");
    write(&c.s.main.join("added"), "private change");
    fs::remove_file(c.s.main.join(".gitignore")).unwrap();
    c.stage_main();
    c.decide("accept");
    assert_eq!(fs::read(&c.user).unwrap(), b"private change");
    assert_eq!(fs::read(c.s.wt.join("product")).unwrap(), b"pending");
    assert_eq!(
        c.read("git-check")["git"]["changed_since_event"],
        json!(["product"])
    );
    c.denied(&c.main(), "main_checkout_unchanged");
}
#[test]
fn reject() {
    let c = Case::new("base");
    let args = c.main();
    let challenge = c.decide("reject");
    c.denied(&args, "stale_revision");
    assert_eq!(c.read("next")["expected"], json!(["abort"]));
    c.wrong(&c.main(), |_| challenge, "main_confirmation_required");
    c.decide("after_reject");
}
#[test]
fn bad_reply() {
    let c = Case::new("base");
    for answer in ["approve", "approve wrong"] {
        c.wrong(
            &c.main(),
            |_| answer.to_owned(),
            "main_confirmation_required",
        )
    }
}
#[test]
fn strict() {
    let c = Case::new("base");
    c.configure(Value::Null, false);
    c.denied(&c.main(), "main_checkout_strict");
    c.denied(&c.extend(json!({"seconds":90})), "no_active_budget");
    let mut args = c.main();
    args.insert(0, "--shadow".into());
    c.denied(&args, "enforce_only");
}
#[test]
fn sanitized_preview() {
    let c = Case::new("base");
    for name in ["unsafe\x1b[2J", "изменение", "password=private"] {
        write(&c.s.main.join(name), "")
    }
    c.decide("sanitized");
}
#[test]
fn scope_and_gate() {
    let c = Case::new("gate");
    write(&c.user, "user changes");
    write(&c.s.wt.join("product"), "pending");
    let outside = c.s.wt.join("outside");
    write(&outside, "");
    c.denied(&c.main(), "outside_scope:outside");
    fs::remove_file(outside).unwrap();
    c.decide("scope");
    assert!(!c.read("next")["expected"]
        .as_array()
        .unwrap()
        .contains(&json!("approve")));
}
#[test]
fn index_only() {
    let c = Case::new("base");
    write(&c.user, "unsaved user edits");
    c.stage_main();
    let tree = c.tree();
    c.decide("index");
    assert_eq!(tree, c.tree());
}
#[test]
fn staged_publish() {
    let c = Case::new("publish");
    write(&c.user, "operator edit");
    c.s.git(&["add", "product"]);
    let tree = c.s.git(&["write-tree"]);
    write(&c.s.wt.join("product"), "another change");
    c.denied(&c.main(), "HEAD_or_index_changed");
    write(&c.s.wt.join("product"), "fixed");
    c.decide("staged");
    assert_eq!(tree, c.s.git(&["write-tree"]));
    assert_eq!(c.read("preflight")["step"], "publish");
}
#[test]
fn inactive_flow() {
    let c = Case::new("aborted");
    c.denied(&c.main(), "main_review_unavailable");
    c.denied(&c.extend(json!({"seconds":200})), "no_active_budget");
}
#[test]
fn review_wrong_flow_and_pending_write() {
    let c = Case::new("base");
    let mut args = c.main();
    args[2] = "another".into();
    c.denied(&args, "invalid_flow_or_event_id");
    let mut st = c.state();
    st["publication"] = json!({"intent":"push"});
    c.save(st);
    c.denied(&c.main(), "main_review_unavailable");
}
#[test]
fn main_decision_keeps_gate_proof() {
    let c = Case::new("gate");
    let snapshot = c.state()["snapshot"].clone();
    write(&c.user, "after review");
    c.decide("proof");
    assert_eq!(c.read("evidence")["blockers"], json!([]));
    let next = c.read("next");
    assert!(next["expected"]
        .as_array()
        .unwrap()
        .contains(&json!("approve")));
    assert_eq!(next["snapshot"], snapshot);
}
