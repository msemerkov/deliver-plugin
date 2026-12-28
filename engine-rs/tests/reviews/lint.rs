use super::*;

// Each field contains at most one path. Never process inserted text as a template.
fn expand_path(s: &str, root: &Path, fixtures: &Path) -> String {
    if s.contains("$root") {
        s.replace("$root", root.to_str().unwrap())
    } else {
        s.replace("$fixtures", fixtures.to_str().unwrap())
    }
}

#[test]
fn literal_fixture_paths() {
    let root = Path::new("/tmp/$fixtures");
    let fixtures = Path::new("/repo/$root");
    assert_eq!(
        expand_path("$root/report", root, fixtures),
        "/tmp/$fixtures/report"
    );
    assert_eq!(
        expand_path("$fixtures/spec", root, fixtures),
        "/repo/$root/spec"
    );
}

// Frozen lint-spec.sh outputs at deliver--v2.8.0. Only created_at, the
// installation and worktree paths, and the 3.0 usage prefix are normalized.
// Reports shared by several cases are stored once.
fn replay(group: &str, count: usize) {
    let root = Sandbox::new();
    let fixtures = Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap()
        .join("evals/fixtures/specs");
    let cases: Value = serde_json::from_str(include_str!("../fixtures/reviews/lint.json")).unwrap();
    let rows = cases[group].as_array().unwrap();
    assert_eq!(rows.len(), count);
    let expand = |s: &str| expand_path(s, &root.0, &fixtures);
    for row in rows {
        let args: Vec<_> = row["args"]
            .as_array()
            .unwrap()
            .iter()
            .map(|arg| expand(arg.as_str().unwrap()))
            .collect();
        if let Some(text) = row["body"].as_str() {
            assert_eq!(root.0.join(&args[0]).parent(), Some(root.0.as_path()));
            fs::write(root.0.join(&args[0]), text).unwrap();
        }
        let dest = row["out"].as_str().map(expand);
        if let Some(path) = &dest {
            assert_eq!(Path::new(path), root.0.join("reports/lint.json"));
            if Path::new(path).exists() {
                fs::remove_file(path).unwrap();
            }
        }
        let out = root.command("lint-spec").args(&args).output().unwrap();
        assert_eq!(
            out.status.code().map(i64::from),
            row["status"].as_i64(),
            "{row}: {out:?}"
        );
        assert_eq!(
            out.stderr,
            row["stderr"].as_str().unwrap_or("").as_bytes(),
            "{row}"
        );
        if let Some(index) = row["report"].as_u64() {
            let raw = if let Some(path) = dest {
                assert!(out.stdout.is_empty());
                fs::read(path).unwrap()
            } else {
                out.stdout
            };
            let mut expected = cases["reports"][index as usize].clone();
            for item in expected["issues"].as_array_mut().unwrap() {
                for value in item.as_object_mut().unwrap().values_mut() {
                    if let Some(s) = value.as_str() {
                        *value = json!(expand(s));
                    }
                }
            }
            assert_eq!(report(&raw), expected, "{row}");
        } else {
            assert_eq!(
                out.stdout,
                row["stdout"].as_str().unwrap_or("").as_bytes(),
                "{row}"
            );
        }
    }
}

#[test]
fn fixtures() {
    replay("fixtures", 10);
}
#[test]
fn cli() {
    replay("cli", 10);
}
#[test]
fn structure() {
    replay("structure", 5);
}
#[test]
fn safeguards() {
    replay("safeguards", 22);
}
