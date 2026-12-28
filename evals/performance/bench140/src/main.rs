mod fixture;
mod report;
#[path = "../../../../engine-rs/tests/common/sandbox.rs"]
mod sandbox;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{env, fs, io::Write, path::Path, process::Command};

const BASE: &str = "1acf0634ab7de64c9173be8842132e6105ee9f41";
const PLATFORMS: [&str; 3] = ["macos-aarch64", "linux-aarch64", "linux-x86_64"];
const STEPS: [&str; 5] = ["init", "red", "implement", "green", "review"];
const ORDER: [&str; 3] = ["base", "candidate", "control"];
const PAIRS: usize = 20;
const SIZES: [usize; 3] = [1000, 10000, 100000];
fn sha(data: impl AsRef<[u8]>) -> String {
    format!("{:x}", Sha256::digest(data.as_ref()))
}

fn version(cmd: &str, arg: &str) -> String {
    let out = Command::new(cmd).arg(arg).output().unwrap();
    assert!(out.status.success());
    String::from_utf8(out.stdout).unwrap().trim().to_owned()
}

fn run(base: &str, candidate: &str, save: Option<(&str, &str)>) {
    let paths = [base, candidate].map(|p| {
        fs::canonicalize(p)
            .unwrap()
            .into_os_string()
            .into_string()
            .unwrap()
    });
    let [base, candidate] = paths.each_ref().map(String::as_str);
    let hashes = || paths.each_ref().map(|p| sha(fs::read(p).unwrap()));
    let initial = hashes();
    let mut output = save.map(|(commit, dir)| {
        let platform = format!("{}-{}", env::consts::OS, env::consts::ARCH);
        let meta = json!({
            "format":1, "platform":platform, "baseline":BASE, "candidate":commit,
            "binaries":initial, "bench":sha(fs::read(env::current_exe().unwrap()).unwrap()),
            "git":version("git","--version"), "kernel":version("uname","-r"),
            "rustc":env!("BENCH_RUSTC")
        });
        report::metadata(&meta, &platform);
        fs::create_dir_all(dir).unwrap();
        let mut f = fs::File::create_new(Path::new(dir).join(format!("{platform}.jsonl"))).unwrap();
        writeln!(f, "{meta}").unwrap();
        f
    });
    let mut series =
        |op: &str, size: usize, edit: bool, sample: &dyn Fn([&str; 3]) -> Vec<Value>| {
            for trial in 1..=2 {
                eprintln!("{op} {size} edit={edit} trial={trial}");
                let mut rows = vec![];
                for pair in 0..if save.is_some() { PAIRS } else { 2 } {
                    let mut names = ORDER;
                    if pair % 2 == 1 {
                        names.reverse();
                    }
                    let block =
                        sample(names.map(|v| if v == "candidate" { candidate } else { base }));
                    assert_eq!(block.len(), 3);
                    for (mut row, name) in block.into_iter().zip(names) {
                        row["pair"] = json!(pair);
                        row["variant"] = json!(name);
                        rows.push(row);
                    }
                }
                let stats = report::stats(
                    &rows,
                    op == "gate_b",
                    if save.is_some() { PAIRS } else { 2 },
                );
                let Some(f) = output.as_mut() else { break };
                assert_eq!(hashes(), initial, "engine changed during run");
                writeln!(
                    f,
                    "{}",
                    json!({"condition":key(op,size,edit),"trial":trial,"rows":rows})
                )
                .unwrap();
                f.sync_data().unwrap();
                if !stats.iter().any(|s| s.noisy()) {
                    break;
                }
            }
        };
    series("gate_b", 12, true, &|es| {
        es.map(|exe| fixture::route(exe, |_, _| {})).to_vec()
    });
    series("resume", 12, false, &fixture::resume);
    for (op, size) in [("next", 12), ("state", 12)]
        .into_iter()
        .chain(if save.is_some() {
            vec![("state", 100000)]
        } else {
            vec![]
        })
        .chain(
            (if save.is_some() { &SIZES[..] } else { &[12] })
                .iter()
                .flat_map(|&n| [("inspect", n), ("cached", n)]),
        )
    {
        fixture::reads(op, size, base, |edit, read| {
            series(op, size, edit, &|es| es.map(read).to_vec())
        });
    }
}
fn key(op: &str, size: usize, edit: bool) -> String {
    format!("{op}/{size}/{}", if edit { "edit" } else { "clean" })
}
fn main() {
    let args: Vec<_> = env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        Some("adapter") if args.len() == 1 => fixture::adapter(),
        Some("run") if args.len() == 5 => run(&args[1], &args[2], Some((&args[3], &args[4]))),
        Some("smoke") if args.len() == 3 => run(&args[1], &args[2], None),
        Some("report") if matches!(args.len(), 2 | 3) => {
            if !report::print(Path::new(&args[1]), args.get(2).map(String::as_str)) {
                std::process::exit(1)
            }
        }
        _ => panic!("expected run BASE EXE SHA DIR, smoke BASE EXE or report DIR [EXPECTED_SHA]"),
    }
}
