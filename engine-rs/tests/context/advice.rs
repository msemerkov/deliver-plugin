use super::*;
use std::os::unix::fs::symlink;
fn advice(name: &str, count: usize) {
    let s = Sandbox::new();
    let cwd = s.root.join("intake");
    fs::create_dir(&cwd).unwrap();
    let path = cwd.join(".deliver.yaml");
    for row in tape(&s, name, count).as_array().unwrap() {
        if path.symlink_metadata().is_ok() {
            fs::remove_file(&path).unwrap()
        }
        match row["profile"].as_str() {
            Some("@link") => symlink("missing", &path).unwrap(),
            Some(data) => fs::write(&path, data).unwrap(),
            None => {}
        }
        let args: Vec<_> = row["args"]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| v.as_str().unwrap())
            .collect();
        let before = snapshot::inventory(&cwd);
        let result = parse(
            bounded::output(s.command(&args).current_dir(&cwd), 10),
            row["code"].as_i64().unwrap().try_into().unwrap(),
        );
        assert_eq!(result, row["reply"], "{args:?}");
        assert_eq!(snapshot::inventory(&cwd), before);
    }
}
#[test]
fn conflict_and_docs() {
    advice("conflict_and_docs", 3)
}
#[test]
fn edges() {
    advice("edges", 5)
}
#[test]
fn holdout() {
    advice("holdout", 17)
}
#[test]
fn patterns_and_validation() {
    advice("patterns_and_validation", 8)
}
#[test]
fn profile_is_data_only() {
    advice("profile_is_data_only", 6)
}
#[test]
fn unknowns_and_invalid_scope() {
    advice("unknowns_and_invalid_scope", 7)
}
