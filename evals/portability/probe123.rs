//! Native test executable and PATH sentinel, used only by runtime123.py.
use std::{env, fs, io::Write, path::Path, process};

fn main() {
    let arg = env::args().next().unwrap();
    let name = Path::new(&arg).file_name().unwrap().to_str().unwrap();
    if matches!(name, "gh" | "glab") {
        if let Some(record) = env::var_os("FAKE_REQUEST") {
            return forge(name, Path::new(&record));
        }
    }
    if name == "gh" {
        assert_eq!(
            env::args().skip(1).collect::<Vec<_>>(),
            ["pr", "checks", "17", "--watch", "--interval", "9"]
        );
        println!("checks done");
        process::exit(8);
    }
    if name == "glab" {
        assert_eq!(
            env::args().skip(1).collect::<Vec<_>>(),
            ["api", "projects/:fullpath/merge_requests/17/pipelines"]
        );
        eprintln!("private diagnostic");
        println!("{}", env::var("PIPELINES").unwrap());
        return;
    }
    if name != "suite" {
        let mut log = fs::OpenOptions::new()
            .append(true)
            .create(true)
            .open(env::var_os("AUDIT_LOG").unwrap())
            .unwrap();
        writeln!(log, "{name}").unwrap();
        process::exit(127);
    }
    if env::args().nth(1).as_deref() == Some("--check") {
        assert_eq!(fs::read("test.txt").unwrap(), fs::read("product").unwrap());
        return;
    }
    assert_eq!(env::var("DELIVER_TEST_ID").unwrap(), "target");
    assert_eq!(env::var("DELIVER_TEST_PATH").unwrap(), "test.txt");
    let expect = fs::read("test.txt").unwrap();
    let actual = fs::read("product").unwrap();
    let failure = if actual != expect {
        r#"<failure type="AssertionError" message="broken"/>"#
    } else {
        ""
    };
    let other = match env::var("DELIVER_TEST_PHASE").unwrap().as_str() {
        "red" => "",
        "green" => {
            if let Some(marker) = env::var_os("PROBE_READY") {
                let ready = Path::new(&marker);
                fs::write(ready, "ready").unwrap();
                let done = ready.with_extension("done");
                for _ in 0..600 {
                    if done.exists() {
                        break;
                    }
                    std::thread::sleep(std::time::Duration::from_millis(50));
                }
                assert!(done.exists());
            }
            r#"<testcase name="other"/>"#
        }
        _ => panic!("missing phase"),
    };
    fs::write(env::var_os("DELIVER_TEST_REPORT").unwrap(),format!(
        r#"<testsuite><discovery><test id="target"/><test id="other"/></discovery><testcase name="target" file="test.txt">{failure}</testcase>{other}</testsuite>"#
    )).unwrap();
    process::exit(i32::from(actual != expect));
}

// A local bare origin receives the push. No forge client or network access.
fn forge(name: &str, record: &Path) {
    let args: Vec<_> = env::args().skip(1).collect();
    let last = args.last().unwrap();
    let output = process::Command::new("git")
        .args(["rev-parse", "HEAD"])
        .output()
        .unwrap();
    assert!(output.status.success());
    let sha = String::from_utf8(output.stdout).unwrap();
    let sha = sha.trim();
    if args[1] == "create" {
        let labels = &args[args.iter().position(|v| v == "--label").unwrap() + 1];
        assert_eq!(labels, "gate-change,team one");
        fs::File::create_new(record).unwrap();
    } else if args[1] == "list" || last.contains("merge_requests?") {
        if !record.exists() {
            println!("[]");
        } else if name == "gh" {
            println!(r#"[{{"number":42,"headRefOid":"{sha}","isCrossRepository":false}}]"#);
        } else {
            println!(r#"[{{"iid":42,"sha":"{sha}","source_project_id":1,"target_project_id":1}}]"#);
        }
    } else if last == "headRefOid,labels" {
        println!(
            r#"{{"headRefOid":"{sha}","labels":[{{"name":"gate-change"}},{{"name":"team one"}}]}}"#
        );
    } else if last.ends_with("/42") {
        println!(r#"{{"sha":"{sha}","target_branch":"main","labels":["gate-change","team one"]}}"#);
    } else if last.contains("/pipelines?") {
        println!("[]");
    } else {
        assert_eq!(args[1], "view");
        println!(r#"{{"headRefOid":"{sha}","state":"OPEN","statusCheckRollup":[]}}"#);
    }
}
