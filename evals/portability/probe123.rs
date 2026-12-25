//! Native test executable and PATH sentinel, used only by runtime123.py.
use std::{env, fs, io::Write, path::Path, process};

fn main() {
    let arg = env::args().next().unwrap();
    let name = Path::new(&arg).file_name().unwrap().to_str().unwrap();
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
