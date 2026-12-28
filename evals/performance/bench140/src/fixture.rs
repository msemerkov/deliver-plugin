use super::*;
use sandbox::Sandbox;
use std::{collections::BTreeMap, time::Instant};

const PRODUCT: &str = "src/0000/000";
const TEST: &str = "target.case";

// Same executable acts as the local project adapter for both engines.
pub fn adapter() {
    let want = fs::read(TEST).unwrap();
    let fail = fs::read(PRODUCT).unwrap() != want;
    let failure = if fail {
        r#"<failure type="AssertionError" message="broken"/>"#
    } else {
        ""
    };
    fs::write(
        env::var_os("DELIVER_TEST_REPORT").unwrap(),
        format!(
            r#"<testsuite><testcase name="{TEST}" file="{TEST}">{failure}</testcase></testsuite>"#
        ),
    )
    .unwrap();
    if fail {
        eprintln!("broken");
        std::process::exit(1);
    }
}

fn setup(size: usize) -> Sandbox {
    let s = Sandbox::new();
    s.git(&["rm", "-q", "product"]);
    fs::write(s.wt.join(".gitignore"), format!(".agents/\n#{:x<54}", "")).unwrap();
    for i in 0..size - 1 {
        let dir = s.wt.join(format!("src/{:04}", i / 1000));
        if i % 1000 == 0 {
            fs::create_dir_all(&dir).unwrap();
        }
        fs::write(dir.join(format!("{:03}", i % 1000)), sha(i.to_string())).unwrap();
    }
    s.git(&["add", "."]);
    s.git(&["commit", "-qm", "seed"]);
    // Replace the sandbox sentinel with the same seed in both temporary checkouts.
    s.git(&["-C", s.main.to_str().unwrap(), "restore", "product"]);
    s.git(&[
        "-C",
        s.main.to_str().unwrap(),
        "merge",
        "--ff-only",
        "feature/demo",
    ]);
    s.git(&["push", "-q", "origin", "main"]);
    assert_eq!(s.git(&["status", "--porcelain"]), "");
    let config = json!({"product":["src"],"tests":[TEST],"expected_failure":"broken",
    "test":[env::current_exe().unwrap(),"adapter"],"regression":{"format":"junit","path":TEST,"id":TEST}});
    fs::write(s.data.join("config.json"), config.to_string()).unwrap();
    s
}

fn cli(s: &Sandbox, exe: &str, args: &[&str]) -> (Value, u64) {
    let mut cmd = s.base(exe);
    cmd.args(args);
    let start = Instant::now();
    let out = cmd.output().unwrap();
    let ns = start.elapsed().as_nanos().try_into().unwrap();
    assert!(out.status.success(), "{exe} {args:?} {out:?}");
    (serde_json::from_slice(&out.stdout).unwrap(), ns)
}

fn init(s: &Sandbox, exe: &str, order: &str) -> (Value, u64) {
    cli(
        s,
        exe,
        &[
            "init",
            "--host",
            "test",
            "--data-class",
            "fixture",
            "--config",
            ".agents/deliver/config.json",
            "--base",
            "main",
            "--route",
            "light",
            "--order",
            order,
        ],
    )
}

fn normalize(mut v: Value, exe: &str) -> String {
    assert_eq!(v["step"], "implement");
    let path = Path::new(v["instructions"]["path"].as_str().unwrap());
    assert!(path.is_file());
    let root = Path::new(exe)
        .ancestors()
        .find(|p| p.ends_with("engine-rs") || p.ends_with("bin"))
        .unwrap()
        .parent()
        .unwrap();
    v["instructions"]["path"] = json!(path.strip_prefix(root).unwrap());
    sha(v.to_string())
}

fn subset(v: &Value, keys: &[&str]) -> Value {
    json!(keys
        .iter()
        .map(|k| (*k, v.get(k).unwrap()))
        .collect::<BTreeMap<_, _>>())
}

pub fn route(exe: &str, mut post_red: impl FnMut(&Sandbox, &Value)) -> Value {
    let s = setup(12);
    let (mut view, ns) = init(&s, exe, "tests-first");
    let mut parts = vec![ns];
    let summarize = |v: &Value| subset(v, &["step", "revision", "expected", "gates"]);
    assert_eq!(view["revision"], 0);
    let mut decisions = vec![summarize(&view)];
    for step in &STEPS[1..] {
        assert_eq!(view["step"], *step);
        match *step {
            "red" => fs::write(s.wt.join(TEST), "fixed").unwrap(),
            "implement" => fs::write(s.wt.join(PRODUCT), "fixed").unwrap(),
            "review" => {
                for (role, path) in view["reports"].as_object().unwrap() {
                    let mut report = view["report_fields"].clone();
                    report["reviewer"] = json!(role);
                    report["verdict"] = json!("NO_OBJECTIONS");
                    report["issues"] = json!([]);
                    fs::write(s.wt.join(path.as_str().unwrap()), report.to_string()).unwrap();
                }
            }
            _ => (),
        }
        let mut args = if matches!(*step, "red" | "green") {
            vec!["run"]
        } else {
            vec!["event", step]
        };
        let rev = view["revision"].to_string();
        args.extend([
            "--flow",
            view["flow_id"].as_str().unwrap(),
            "--rev",
            &rev,
            "--id",
            step,
        ]);
        let (next, cost) = cli(&s, exe, &args);
        assert_eq!(next["revision"], parts.len());
        assert_eq!(next["flow_id"], view["flow_id"]);
        view = next;
        if *step == "red" {
            post_red(&s, &view);
        }
        decisions.push(summarize(&view));
        parts.push(cost);
    }
    assert_eq!(view["step"], "gate_b");
    assert_eq!(view["gates"]["gate_b"], "waiting");
    assert_eq!(
        s.git(&["-C", s.main.to_str().unwrap(), "status", "--porcelain"]),
        ""
    );
    json!({"ns":parts.iter().sum::<u64>(),"parts":parts,"reply":sha(json!(decisions).to_string())})
}

fn digest(s: &Sandbox) -> [String; 2] {
    ["state.json", "fingerprints.bin"].map(|name| sha(fs::read(s.data.join(name)).unwrap()))
}

pub fn resume(exes: [&str; 3]) -> Vec<Value> {
    let mut rows = vec![];
    route(exes[1], |s, view| {
        let before = digest(s);
        for exe in exes {
            let (answer, ns) = cli(s, exe, &["next"]);
            assert_eq!(answer["flow_id"], view["flow_id"]);
            assert_eq!(answer["revision"], 1);
            assert_eq!(before, digest(s));
            rows.push(json!({"ns":ns,"reply":normalize(answer,exe)}));
        }
    });
    rows
}

pub fn reads(
    op: &str,
    size: usize,
    base: &str,
    mut series: impl FnMut(bool, &dyn Fn(&str) -> Value),
) {
    let s = setup(size);
    init(&s, base, "code-first");
    let before = digest(&s);
    let state: Value =
        serde_json::from_slice(&fs::read(s.data.join("state.json")).unwrap()).unwrap();
    assert_eq!(state["fingerprint_cache"], before[1]);
    assert_eq!(
        fs::metadata(s.data.join("fingerprints.bin")).unwrap().len(),
        size as u64 * 64
    );
    let mut files = state["before"]["files"].clone();
    assert_eq!(files.as_object().unwrap().len(), size);
    let args: &[&str] = match op {
        "inspect" => &["snapshot", "--inspect"],
        "cached" => &["snapshot"],
        "state" => &["validate-state"],
        "next" => &["next"],
        _ => unreachable!(),
    };
    for edit in [false, true] {
        if edit {
            if matches!(op, "state" | "next") {
                break;
            }
            fs::write(s.wt.join(PRODUCT), [b'x'; 64]).unwrap();
            let mode = files[PRODUCT].as_str().unwrap().split(':').next().unwrap();
            files[PRODUCT] = json!(format!("{mode}:{}", sha([b'x'; 64])));
            assert_eq!(s.git(&["diff", "--name-only"]), PRODUCT);
        }
        let expected = match op {
            "next" => normalize(cli(&s, base, args).0, base),
            "state" => {
                sha(subset(&state, &["version", "mode", "flow_id", "revision", "step"]).to_string())
            }
            _ => sha(json!({"snapshot":sha(files.to_string()),"count":size}).to_string()),
        };
        series(edit, &|exe| {
            let (reply, ns) = cli(&s, exe, args);
            let got = if op == "next" {
                normalize(reply, exe)
            } else {
                sha(reply.to_string())
            };
            assert_eq!(got, expected, "{op} {size} {edit}");
            assert_eq!(before, digest(&s));
            json!({"ns":ns,"reply":got})
        });
    }
    assert_eq!(
        s.git(&["-C", s.main.to_str().unwrap(), "status", "--porcelain"]),
        ""
    );
}
