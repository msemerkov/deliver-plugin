//! Repository Rust checks. Bootstrap with rustc --edition 2021 tools/check.rs.
use std::{
    collections::BTreeSet,
    env, fs,
    io::{self, Write},
    os::unix::{fs::DirBuilderExt, process::ExitStatusExt},
    path::{Path, PathBuf},
    process::{Command, ExitCode, Stdio},
};

const HELP: &str = "Usage: check [--offline] [--package engine-rs|updater-rs]";
const ENGINE: &str = "engine-rs";
const SCHEMA: &str = "engine-rs/schema-tests";
const UPDATER: &str = "updater-rs";
// Entry points executed as child processes by the regression suite. They
// require private fixtures and must never be run directly in the checkout.
const HELPERS: [&str; 6] = [
    "chat::hook::replay",
    "ci::replay",
    "projection::replay",
    "publication_replay",
    "spec_contract::replay",
    "storage::crash_writer",
];

#[derive(Debug)]
struct Failure(u8, String);
type Result<T> = std::result::Result<T, Failure>;
impl From<io::Error> for Failure {
    fn from(e: io::Error) -> Self {
        Self(1, e.to_string())
    }
}
#[derive(Default)]
struct Options {
    package: Option<String>,
    offline: bool,
}
fn options(args: impl IntoIterator<Item = String>) -> Result<Options> {
    let mut opts = Options::default();
    let mut args = args.into_iter();
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--offline" if !opts.offline => opts.offline = true,
            "--package" if opts.package.is_none() => {
                let name = args.next();
                if !matches!(name.as_deref(), Some(ENGINE | UPDATER)) {
                    return Err(Failure(2, HELP.into()));
                }
                opts.package = name;
            }
            _ => return Err(Failure(2, HELP.into())),
        }
    }
    Ok(opts)
}

struct Scratch(PathBuf);
impl Scratch {
    fn create() -> Result<Self> {
        for n in 0..100 {
            let dir = env::temp_dir().join(format!("deliver-check-{}-{n}", std::process::id()));
            match fs::DirBuilder::new().mode(0o700).create(&dir) {
                Ok(()) => return Ok(Self(dir.canonicalize()?)),
                Err(e) if e.kind() == io::ErrorKind::AlreadyExists => continue,
                Err(e) => return Err(e.into()),
            }
        }
        Err(Failure(
            1,
            "cannot allocate a private check directory".into(),
        ))
    }
}
impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn execute(cmd: &mut Command) -> Result<String> {
    eprintln!("+ {cmd:?}");
    let output = cmd
        .stderr(Stdio::inherit())
        .output()
        .map_err(|e| Failure(1, format!("{cmd:?}: {e}")))?;
    io::stdout().write_all(&output.stdout)?;
    if !output.status.success() {
        let code = output
            .status
            .code()
            .unwrap_or_else(|| 128 + output.status.signal().unwrap_or(0));
        return Err(Failure(code as u8, format!("{cmd:?}: {}", output.status)));
    }
    String::from_utf8(output.stdout).map_err(|e| Failure(1, e.to_string()))
}

// Check every libtest binary independently. Even a successful cargo exit can
// mean zero matching tests. Do not mix the tool/schema logs with engine evidence.
fn verify(log: &str, package: &str) -> Result<()> {
    let bad = || {
        Failure(
            1,
            format!("{package}: incomplete, filtered or unexpected libtest output"),
        )
    };
    let mut expected = BTreeSet::new();
    if package == ENGINE {
        expected.extend(HELPERS);
    }
    let (mut ran, mut passed, mut ignored, mut suites) = (None, 0usize, 0usize, 0usize);
    for line in log.lines() {
        if let Some(count) = line
            .strip_prefix("running ")
            .and_then(|s| s.strip_suffix(" tests").or_else(|| s.strip_suffix(" test")))
        {
            if ran.is_some() {
                return Err(bad());
            }
            ran = Some(count.parse::<usize>().map_err(|_| bad())?);
        } else if let Some(stats) = line.strip_prefix("test result: ") {
            if ran.take() != Some(passed + ignored)
                || !stats.starts_with(&format!(
                    "ok. {passed} passed; 0 failed; {ignored} ignored; 0 measured; 0 filtered out;"
                ))
                || (passed == 0 && package != UPDATER)
            {
                return Err(bad());
            }
            passed = 0;
            ignored = 0;
            suites += 1;
        } else if let Some((name, result)) = line
            .strip_prefix("test ")
            .and_then(|s| s.split_once(" ... "))
        {
            if ran.is_none() {
                return Err(bad());
            }
            if result == "ok" {
                passed += 1;
            } else if result.starts_with("ignored, ") && expected.remove(name) {
                ignored += 1;
            } else {
                return Err(bad());
            }
        }
    }
    if ran.is_some() || suites == 0 || !expected.is_empty() {
        return Err(bad());
    }
    Ok(())
}

fn tool(
    source: &str,
    output: &Path,
    test: bool,
    run: &mut impl FnMut(&mut Command) -> Result<String>,
) -> Result<()> {
    let mut build = Command::new("rustc");
    build.args(["--edition", "2021", "-D", "warnings"]);
    if test {
        build.arg("--test");
    }
    run(build.arg(source).arg("-o").arg(output))?;
    if test {
        let log = run(Command::new(output).args(["--format", "pretty", "--color", "never"]))?;
        verify(&log, source)?;
    }
    Ok(())
}

fn check(
    opts: Options,
    root: &Path,
    tmp: &Path,
    mut run: impl FnMut(&mut Command) -> Result<String>,
) -> Result<()> {
    let engine = opts.package.as_deref() != Some(UPDATER);
    let mut packages = Vec::new();
    if engine {
        packages.extend([SCHEMA, ENGINE]);
    }
    if opts.package.as_deref() != Some(ENGINE) {
        packages.push(UPDATER);
    }
    let mut fmt = Command::new("rustfmt");
    fmt.args(["--edition", "2021", "--check", "tools/check.rs"]);
    if engine {
        fmt.arg("engine-rs/tools/coverage.rs");
    }
    run(&mut fmt)?;
    tool("tools/check.rs", &tmp.join("check-tests"), true, &mut run)?;
    let coverage = tmp.join("coverage");
    if engine {
        let source = "engine-rs/tools/coverage.rs";
        tool(source, &tmp.join("coverage-tests"), true, &mut run)?;
        tool(source, &coverage, false, &mut run)?;
    }
    for package in &packages {
        run(Command::new("cargo")
            .current_dir(root.join(package))
            .args(["fmt", "--all", "--check"]))?;
    }
    let cargo = |package: &str, action: &str| {
        let mut cmd = Command::new("cargo");
        cmd.current_dir(root.join(package)).args([
            action,
            "--locked",
            "--no-default-features",
            "--target-dir",
            "target",
        ]);
        if opts.offline {
            cmd.arg("--offline");
        }
        cmd
    };
    for package in &packages {
        run(cargo(package, "clippy").args(["--all-targets", "--", "-D", "warnings"]))?;
    }
    for package in packages {
        run(cargo(package, "build").arg("--release"))?;
        let mut test = cargo(package, "test");
        test.args([
            "--release",
            "--all-targets",
            "--",
            "--format",
            "pretty",
            "--color",
            "never",
        ]);
        test.env_remove("RUST_TEST_NOCAPTURE")
            .env_remove("DELIVER_SCHEMA_VALIDATOR");
        if package == ENGINE {
            let validator = root
                .join(SCHEMA)
                .join("target/release/validate-deliver-state")
                .canonicalize()?;
            test.env("DELIVER_SCHEMA_VALIDATOR", validator)
                .arg("--show-output");
        }
        let log = run(&mut test)?;
        verify(&log, package)?;
        if package == ENGINE {
            let file = tmp.join("engine-results");
            fs::write(&file, log)?;
            run(Command::new(&coverage)
                .arg("--schema")
                .stdin(fs::File::open(file)?))?;
        }
    }
    Ok(())
}

fn start() -> Result<()> {
    let args = env::args().skip(1).collect::<Vec<_>>();
    if args == ["--help"] {
        println!("{HELP}");
        return Ok(());
    }
    let opts = options(args)?;
    let tmp = Scratch::create()?;
    check(opts, &env::current_dir()?, &tmp.0, execute)
}
fn main() -> ExitCode {
    match start() {
        Ok(()) => ExitCode::SUCCESS,
        Err(Failure(code, msg)) => {
            eprintln!("{msg}");
            ExitCode::from(code)
        }
    }
}
#[cfg(test)]
#[path = "check_tests.rs"]
mod tests;
