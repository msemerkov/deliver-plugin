//! Exercise the full command plan with an in-process substitute for the tools.
use super::*;
use std::ffi::OsStr;
const OK:&str="running 1 test\ntest one ... ok\ntest result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0s\n";
const EMPTY:&str="running 0 tests\ntest result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0s\n";
fn engine() -> String {
    let mut log = "running 7 tests\ntest engine ... ok\n".to_string();
    for name in HELPERS {
        log += &format!("test {name} ... ignored, isolated helper\n");
    }
    log+"test result: ok. 1 passed; 0 failed; 6 ignored; 0 measured; 0 filtered out; finished in 0s\n\nsuccesses:\n\n---- engine stdout ----\nschema checked\n"
}

#[test]
fn rejects_filters_and_duplicate_options() {
    for args in [
        "--package",
        "--package missing",
        "--offline --offline",
        "--package engine-rs --package updater-rs",
        "-- --ignored",
        "--features legacy-compat",
        "--skip a",
    ] {
        assert!(matches!(
            options(args.split_whitespace().map(str::to_owned)),
            Err(Failure(2, _))
        ));
    }
}
#[test]
fn no_filtered_missing_or_unexpected_ignored_tests() {
    let good = engine();
    verify(&good, ENGINE).unwrap();
    verify(EMPTY, UPDATER).unwrap();
    for bad in [
        String::new(),
        EMPTY.into(),
        good.replace("0 filtered", "1 filtered"),
        good.replace("chat::hook::replay", "other"),
        good.replace("ci::replay", "chat::hook::replay"),
        good.replace(" ... ok", " ... FAILED"),
        good.replace("7 tests", "6 tests"),
        good.replace("0 failed", "2 failed"),
        good.replace("test result: ok.", "truncated"),
        good.clone() + EMPTY,
        good.clone() + "running 1 test\n",
        good.clone() + &good,
    ] {
        assert!(verify(&bad, ENGINE).is_err(), "{bad}");
    }
    assert!(verify(EMPTY, SCHEMA).is_err());
    assert!(verify("no tests", UPDATER).is_err());
}

fn fake(opts: Options, tmp: &Path, fail_at: Option<usize>, calls: &mut Vec<String>) -> Result<()> {
    let root = tmp.join("repository with spaces");
    let validator = root
        .join(SCHEMA)
        .join("target/release/validate-deliver-state");
    let offline = opts.offline;
    check(opts, &root, tmp, |cmd| {
        let program = Path::new(cmd.get_program())
            .file_name()
            .unwrap()
            .to_str()
            .unwrap();
        let args: Vec<_> = cmd.get_args().map(|s| s.to_str().unwrap()).collect();
        let package = cmd
            .get_current_dir()
            .map(|p| p.strip_prefix(&root).unwrap().to_str().unwrap());
        calls.push(if let Some(p) = package {
            format!("{p} {}", args[0])
        } else {
            program.to_owned()
        });
        if fail_at == Some(calls.len()) {
            return Err(Failure(33, "stub failed".into()));
        }
        match program {
            "cargo" => {
                let p = package.unwrap();
                if args[0] == "fmt" {
                    assert_eq!(args, ["fmt", "--all", "--check"]);
                    return Ok(String::new());
                }
                assert!(args.contains(&"--locked") && args.contains(&"--no-default-features"));
                assert_eq!(args.contains(&"--offline"), offline);
                assert!(!args.contains(&"--features"));
                match args[0] {
                    "clippy" => assert!(args.ends_with(&["--all-targets", "--", "-D", "warnings"])),
                    "build" => {
                        assert!(args.contains(&"--release"));
                        if p == SCHEMA {
                            fs::create_dir_all(validator.parent().unwrap())?;
                            fs::write(&validator, b"fixture")?;
                        }
                    }
                    "test" => {
                        assert!(args.contains(&"--release") && args.contains(&"--all-targets"));
                        let env = cmd
                            .get_envs()
                            .find(|(k, _)| *k == OsStr::new("DELIVER_SCHEMA_VALIDATOR"))
                            .unwrap()
                            .1;
                        if p == ENGINE {
                            assert_eq!(env, Some(validator.as_os_str()));
                            assert!(args.ends_with(&[
                                "--",
                                "--format",
                                "pretty",
                                "--color",
                                "never",
                                "--show-output"
                            ]));
                            return Ok(engine());
                        }
                        assert!(env.is_none());
                        return Ok(if p == UPDATER { EMPTY } else { OK }.into());
                    }
                    _ => panic!("{cmd:?}"),
                }
            }
            "check-tests" | "coverage-tests" => return Ok(OK.into()),
            "coverage" => {
                assert_eq!(args, ["--schema"]);
                assert_eq!(fs::read_to_string(tmp.join("engine-results"))?, engine());
            }
            "rustfmt" | "rustc" => {}
            _ => panic!("{cmd:?}"),
        }
        Ok(String::new())
    })
}

#[test]
fn checks_all_packages_and_forwards_only_engine_evidence() {
    let tmp = Scratch::create().unwrap();
    let mut calls = Vec::new();
    fake(
        Options {
            offline: true,
            ..Default::default()
        },
        &tmp.0,
        None,
        &mut calls,
    )
    .unwrap();
    for p in [SCHEMA, ENGINE, UPDATER] {
        let cmds = calls
            .iter()
            .filter_map(|line| line.strip_prefix(&format!("{p} ")))
            .collect::<Vec<_>>();
        assert_eq!(cmds, ["fmt", "clippy", "build", "test"]);
    }
    assert!(calls.contains(&"check-tests".to_string()));
    assert!(calls.contains(&"coverage-tests".to_string()));
    assert_eq!(calls.iter().filter(|s| *s == "coverage").count(), 1);
    let count = calls.len();
    for i in 1..=count {
        calls.clear();
        let err = fake(Options::default(), &tmp.0, Some(i), &mut calls).unwrap_err();
        assert_eq!(err.0, 33);
        assert_eq!(calls.len(), i);
    }
}
#[test]
fn package_selection() {
    for selected in [ENGINE, UPDATER] {
        let tmp = Scratch::create().unwrap();
        let mut calls = Vec::new();
        let opts = options(["--package", selected].map(str::to_owned)).unwrap();
        fake(opts, &tmp.0, None, &mut calls).unwrap();
        for p in [SCHEMA, ENGINE, UPDATER] {
            assert_eq!(
                calls.contains(&format!("{p} test")),
                p == selected || (p == SCHEMA && selected == ENGINE)
            );
        }
        assert_eq!(calls.contains(&"coverage".to_string()), selected == ENGINE);
    }
}
#[test]
fn nonzero_exit_and_missing_program_fail() {
    let tmp = Scratch::create().unwrap();
    let missing = tmp.0.join("not-installed");
    assert_eq!(execute(&mut Command::new(missing)).unwrap_err().0, 1);
    assert_eq!(
        execute(&mut Command::new("/usr/bin/false")).unwrap_err().0,
        1
    );
}
