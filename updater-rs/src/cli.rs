//! User-facing commands in the same authenticated executable as bootstrap.
use super::*;
use std::{collections::BTreeMap, ffi::OsString};

const HELP: &str = "deliver --version
deliver version [--json]
deliver doctor --host HOST
deliver install [--kit KIT --kit-sha256 HEX] --bundle FILE [--index FILE]
deliver update --check [--index FILE] [--bundle FILE]
deliver update --bundle FILE [--index FILE]
deliver rollback --sequence N
deliver register --target HOST
Options after command: --store ABSOLUTE_PATH (default $HOME/.deliver-native)
Registration on install/update/rollback: --target HOST (default all)
HOST: antigravity | claude | codex | kimi-code | all
Opt in to Codex chat during registration: --chat-approvals
All update inputs are local. Default check source: STORE/update.index";

fn store_path(path: Option<&str>) -> Result<PathBuf> {
    let root = match path {
        Some(p) => PathBuf::from(p),
        None => PathBuf::from(env::var_os("HOME").ok_or("missing HOME")?).join(".deliver-native"),
    };
    let text = root.to_str().ok_or("store must be UTF-8")?;
    if !root.is_absolute()
        || text.chars().any(char::is_control)
        || text
            .split('/')
            .skip(1)
            .any(|p| matches!(p, "" | "." | ".."))
    {
        return Err("normalized absolute store path required".into());
    }
    Ok(root)
}

fn options(args: &[OsString]) -> Result<BTreeMap<&str, &str>> {
    let mut result = BTreeMap::new();
    let mut it = args.iter();
    while let Some(key) = it.next() {
        let key = key.to_str().ok_or("invalid flag")?;
        let val = match key {
            "--json" | "--check" | "--chat-approvals" => "",
            "--host" | "--kit" | "--kit-sha256" | "--bundle" | "--index" | "--target"
            | "--sequence" | "--store" => it
                .next()
                .and_then(|v| v.to_str())
                .filter(|v| !v.is_empty() && !v.starts_with("--"))
                .ok_or_else(|| format!("missing value for {key}"))?,
            _ => return Err(format!("unknown option\n{HELP}").into()),
        };
        if result.insert(key, val).is_some() {
            return Err(format!("duplicate option: {key}").into());
        }
    }
    Ok(result)
}

fn host(s: &str) -> bool {
    matches!(s, "antigravity" | "claude" | "codex" | "kimi-code" | "all")
}

fn finish(store: &Store, target: &str, chat: bool) -> Result<()> {
    let sequence = store.current()?;
    let retry = format!(
        "deliver register --store {} --target {target}{}",
        package::quote(&store.root)?,
        if chat { " --chat-approvals" } else { "" }
    );
    let fail = |e: Box<dyn std::error::Error>| {
        format!("release {sequence} selected, client setup incomplete: {e}. Check deliver version and retry: {retry}")
    };
    // Registration stops writing on the first failure. Always inspect every
    // requested host, even those skipped, before returning the primary error.
    let registration = store.register(target, chat);
    let diagnostics = store.health(target).and_then(|mut report| {
        report["registration_ok"] = registration.is_ok().into();
        if registration.is_err() {
            report["ok"] = false.into();
        }
        if chat {
            let client = &mut report["clients"]["codex"];
            if let Some(cmd) = client["retry"].as_str() {
                client["retry"] = format!("{cmd} --chat-approvals").into();
            }
        }
        show_health(report)
    });
    registration.and(diagnostics).map_err(|e| fail(e).into())
}

fn show_health(report: serde_json::Value) -> Result<()> {
    println!("{report}");
    if report["ok"] != true {
        return Err("client checks failed".into());
    }
    Ok(())
}

enum Action<'a> {
    Version(bool),
    Doctor(&'a str),
    Check {
        bundle: Option<&'a Path>,
        index: Option<&'a Path>,
    },
    Modify {
        change: Change<'a>,
        target: &'a str,
        chat: bool,
    },
}
enum Change<'a> {
    Register,
    Rollback(u64),
    Install {
        first: bool,
        kit: Option<(&'a Path, &'a str)>,
        bundle: &'a Path,
        index: Option<&'a Path>,
    },
}
fn parse<'a>(op: &str, args: &'a [OsString]) -> Result<(PathBuf, Action<'a>)> {
    let mut opts = options(args)?;
    let root = store_path(opts.remove("--store"))?;
    let action = match op {
        "version" => Action::Version(opts.remove("--json").is_some()),
        "doctor" => Action::Doctor(
            opts.remove("--host")
                .filter(|h| host(h))
                .ok_or("expected --host HOST")?,
        ),
        "update" if opts.remove("--check").is_some() => Action::Check {
            bundle: opts.remove("--bundle").map(Path::new),
            index: opts.remove("--index").map(Path::new),
        },
        _ => {
            let target = match opts.remove("--target") {
                None if op == "register" => return Err("missing --target".into()),
                other => other.unwrap_or("all"),
            };
            let chat = opts.remove("--chat-approvals").is_some();
            if !host(target) || chat && !matches!(target, "all" | "codex") {
                return Err("invalid target or chat option".into());
            }
            let change = match op {
                "register" => Change::Register,
                "rollback" => {
                    let text = opts.remove("--sequence").ok_or("missing --sequence")?;
                    let n = text.parse::<u64>()?;
                    if n == 0 || n.to_string() != text {
                        return Err("invalid --sequence".into());
                    }
                    Change::Rollback(n)
                }
                "install" | "update" => {
                    let kit = if op == "install" {
                        match (opts.remove("--kit"), opts.remove("--kit-sha256")) {
                            (Some(path), Some(hex)) => Some((Path::new(path), hex)),
                            (None, None) => None,
                            _ => {
                                return Err(
                                    "--kit and --kit-sha256 must be supplied together".into()
                                )
                            }
                        }
                    } else {
                        None
                    };
                    Change::Install {
                        first: op == "install",
                        kit,
                        bundle: Path::new(opts.remove("--bundle").ok_or("missing --bundle")?),
                        index: opts.remove("--index").map(Path::new),
                    }
                }
                _ => return Err(HELP.into()),
            };
            Action::Modify {
                change,
                target,
                chat,
            }
        }
    };
    if let Some(key) = opts.keys().next() {
        return Err(format!("unexpected option: {key}").into());
    }
    Ok((root, action))
}

fn apply(root: &Path, change: Change) -> Result<Store> {
    if let Change::Install {
        kit: Some((kit, hash)),
        ..
    } = change
    {
        bootstrap::provision(root, kit, hash)?;
    }
    let store = Store::open(root)?;
    match change {
        Change::Install {
            first,
            bundle,
            index,
            ..
        } => {
            if first {
                match store.root.join("current").symlink_metadata() {
                    Ok(_) => return Err("already installed; use deliver update".into()),
                    Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
                    Err(e) => return Err(e.into()),
                }
            } else {
                store.active()?;
            }
            let pkg = store.matched(bundle, index)?;
            store.install_verified(pkg)?;
        }
        Change::Rollback(id) => {
            if id >= store.current()? {
                return Err("rollback requires a previous sequence".into());
            }
            store.select(id)?;
        }
        Change::Register => (),
    }
    Ok(store)
}

pub(super) fn dispatch(argv: &[OsString]) -> Result<bool> {
    let Some((cmd, args)) = argv.split_first() else {
        return Err(HELP.into());
    };
    let op = match cmd.to_str() {
        Some("--version") if args.is_empty() => {
            println!(
                "deliver {} {}",
                env!("CARGO_PKG_VERSION"),
                index::platform()
            );
            return Ok(true);
        }
        Some("--help" | "help" | "-h") if args.is_empty() => {
            println!("{HELP}");
            return Ok(true);
        }
        Some("install" | "register")
            if args.first().is_some_and(|p| Path::new(p).is_absolute()) =>
        {
            return Ok(false)
        }
        Some(op @ ("version" | "doctor" | "install" | "register" | "update" | "rollback")) => op,
        _ => return Ok(false),
    };
    let (root, action) = parse(op, args)?;
    match action {
        Action::Check { bundle, index } => {
            println!("{}", Store::inspect(&root)?.check_update(bundle, index)?)
        }
        Action::Version(json) => {
            let current = Store::inspect(&root)?.active()?.info();
            if json {
                println!(
                    "{}",
                    serde_json::json!({"cli":env!("CARGO_PKG_VERSION"),"platform":index::platform(),"current":current})
                );
            } else {
                println!(
                    "Deliver {} (sequence {}, {}, CLI {})",
                    current["version"].as_str().ok_or("missing version")?,
                    current["sequence"],
                    index::platform(),
                    env!("CARGO_PKG_VERSION")
                );
            }
        }
        Action::Doctor(target) => show_health(Store::inspect(&root)?.health(target)?)?,
        Action::Modify {
            change,
            target,
            chat,
        } => finish(&apply(&root, change)?, target, chat)?,
    }
    Ok(true)
}
