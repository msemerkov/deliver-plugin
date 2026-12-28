//! Experimental v2 CLI. Publication requires verified authorization.
// Only oracle builds reproduce the old script names in usage errors.
macro_rules! usage {
    ($name:literal, $($args:literal),+) => {
        if cfg!(feature="legacy-compat") {
            concat!("Usage: ", $name, ".sh ", $($args),+)
        } else {
            concat!("Usage: deliver-engine ", $name, " ", $($args),+)
        }
    };
}

mod admission;
mod admission_claude;
mod advice;
mod alerts;
mod analysis;
mod batch;
mod budget;
mod canonical;
mod chat;
#[cfg(all(test, not(feature = "legacy-compat")))]
#[path = "../tests/chat/replay.rs"]
mod chat_replay;
mod checks;
mod ci;
mod client;
mod config;
mod context;
mod doctor;
mod event;
#[cfg(all(test, not(feature = "legacy-compat")))]
#[path = "../tests/events/fault.rs"]
mod event_fault;
mod gate;
mod github;
mod gitlab;
mod guards;
mod guidance;
mod handoff;
mod initialize;
mod intake;
#[cfg(all(test, not(feature = "legacy-compat")))]
#[path = "../tests/intake/fault.rs"]
mod intake_fault;
mod lint;
mod maintenance;
mod matrix;
mod metrics;
#[cfg(all(test, not(feature = "legacy-compat")))]
#[path = "../tests/metrics/projection.rs"]
mod metrics_projection;
mod migration;
#[cfg(all(test, not(feature = "legacy-compat")))]
#[path = "../tests/migration/fault.rs"]
mod migration_fault;
mod operator;
mod profile;
mod projection;
mod publish;
#[cfg(all(test, not(feature = "legacy-compat")))]
#[path = "../tests/publish/replay.rs"]
mod publish_replay;
mod ready;
mod reconcile;
mod regression;
mod reports;
mod review;
mod review_stop;
mod routes;
mod runner;
#[cfg(all(test, not(feature = "legacy-compat")))]
#[path = "../tests/reviews/spec.rs"]
mod spec_contract;
mod state;
mod storage;
#[cfg(all(test, not(feature = "legacy-compat")))]
#[path = "../tests/common/bounded.rs"]
mod test_bounded;
#[cfg(all(test, not(feature = "legacy-compat")))]
#[path = "../tests/common/crash.rs"]
mod test_crash;
#[cfg(all(test, not(feature = "legacy-compat")))]
#[path = "../tests/common/hash.rs"]
mod test_hash;
#[cfg(all(test, not(feature = "legacy-compat")))]
#[path = "../tests/common/sandbox.rs"]
mod test_sandbox;
mod transition;
mod view;
mod watch;
mod workspace;

use serde_json::{json, Value};
use std::env;
use std::path::{Path, PathBuf};

fn engine_path() -> std::io::Result<PathBuf> {
    // macOS may return the launch path through a client's symlinked bin.
    env::current_exe()?.canonicalize()
}

fn plugin_root() -> Result<PathBuf> {
    // Resolve from the executable, never from the project being inspected.
    let binary = engine_path().map_err(|_| "plugin_root_unavailable")?;
    let dir = binary.parent().ok_or("plugin_root_unavailable")?;
    if dir.ends_with("bin") {
        return Ok(dir.parent().ok_or("plugin_root_unavailable")?.to_owned());
    }
    if let Some(repo) = dir
        .ancestors()
        .find(|p| p.ends_with("engine-rs"))
        .and_then(Path::parent)
    {
        return Ok(repo.to_owned());
    }
    Ok(PathBuf::new())
}

type Result<T> = std::result::Result<T, String>;

fn run(args: &[String], note: &mut Option<Value>) -> Result<Value> {
    let args: Vec<_> = args.iter().map(String::as_str).collect();
    let mut args = args.as_slice();
    let mut shadow = false;
    let mut compact = false;
    while let Some((flag, rest)) = args.split_first() {
        match *flag {
            "--shadow" => shadow = true,
            "--compact" => compact = true,
            _ => break,
        }
        args = rest;
    }

    let mut options = args.to_vec();
    if matches!(
        args,
        [
            "status"
                | "ready"
                | "event"
                | "sync-chat"
                | "prune-logs"
                | "watchdog"
                | "review-main"
                | "extend-budget"
                | "run"
                | "ship"
                | "resume"
                | "reconcile"
                | "sync-ci"
                | "migrate"
                | "init"
                | "profile"
                | "matrix"
                | "doctor"
                | "preflight"
                | "git-check"
                | "evidence"
                | "recommend-route"
                | "analyze"
                | "read"
                | "handoff",
            ..
        ]
    ) {
        let mut literal = false;
        options.retain(|v| {
            literal |= *v == "--";
            let flag = !literal && *v == "--compact";
            compact |= flag;
            !flag
        });
        args = &options;
    } else if matches!(args, ["steps" | "mode" | "next", ..]) {
        compact |= args.last() == Some(&"--compact");
        args = args.strip_suffix(&["--compact"]).unwrap_or(args);
    } else if compact {
        return Err("unsupported_command".into());
    }
    ready::dispatch(args, shadow, compact, note, |note| {
        let result = match args {
            ["steps", route] => routes::labels(route, "code-first"),
            ["steps", route, order] => routes::labels(route, order),
            ["init" | "profile" | "migrate", _, ..] => {
                intake::run(args, shadow, compact, &plugin_root()?)
            }
            ["extend-budget" | "review-main", ..] => {
                operator::run(args, shadow, compact, &plugin_root()?, note)
            }
            ["ship", _, ..] => event::ship(&args[1..], shadow, compact, &plugin_root()?, note),
            ["event" | "run", _, ..] => event::run(args, shadow, compact, &plugin_root()?, note),
            ["resume"] => event::resume(shadow, compact, &plugin_root()?, note),
            ["reconcile", "--all"]
            | ["reconcile", "--dry-run", "--all"]
            | ["reconcile", "--all", "--dry-run"] => batch::run(shadow, args.len() == 3),
            ["reconcile" | "sync-ci"] | ["reconcile" | "sync-ci", "--dry-run"] => {
                reconcile::run(shadow, args.len() == 2, note)
            }
            ["sync-chat"] => event::sync_chat(shadow, compact, &plugin_root()?, note),
            ["mode"] => state::engine_mode(),
            ["status"] => reports::status(state::load(shadow)?, compact),
            ["prune-logs"] => maintenance::prune(shadow),
            ["watchdog", rest @ ..] => maintenance::watchdog(rest, shadow),
            ["status", "--all"] => reports::status_all(),
            ["analyze"] => analysis::analyze(&state::load(shadow)?),
            ["recommend-route", rest @ ..] => advice::recommend(rest),
            ["doctor"] => doctor::doctor(&plugin_root()?, !cfg!(feature = "legacy-compat"), None),
            ["doctor", "--native"] => doctor::doctor(&plugin_root()?, true, None),
            ["doctor", "--host", host] => doctor::doctor(&plugin_root()?, true, Some(host)),
            ["preflight"] => {
                guards::preflight(&state::load(shadow)?, &plugin_root()?, compact, note)
            }
            ["matrix" | "git-check" | "evidence" | "read" | "handoff", ..] if shadow => {
                Err("enforce_only".into())
            }
            ["handoff" | "read", ..] => context::run(args, &plugin_root()?, compact, note),
            ["git-check"] => guards::git_check(),
            ["matrix"] | ["matrix", "--template"] => {
                reports::matrix(&state::load(false)?, args.len() == 2)
            }
            ["evidence"] => reports::evidence(&state::load(false)?),
            ["snapshot"] if !shadow => workspace::snapshot(None),
            ["snapshot", "--inspect"] => workspace::snapshot(Some(&state::load(shadow)?)),
            ["validate-state"] => {
                let s = state::load(shadow)?;
                Ok(json!({"version":2, "mode":s["mode"],"flow_id":s["flow_id"],
                      "revision":s["revision"],"step":s["step"]}))
            }
            ["next"] => view::next(&state::load(shadow)?, &plugin_root()?, compact),
            ["next", "--plugin-root", root] if Path::new(root).is_absolute() => {
                view::next(&state::load(shadow)?, Path::new(root), compact)
            }
            _ => Err("unsupported_command".into()),
        };
        if !shadow
            && matches!(args, ["ship" | "event" | "run", _, ..] | ["resume"])
            && result
                .as_ref()
                .is_err_and(|e| !e.starts_with("usage:") && e != "invalid_argument")
        {
            if let Ok(s) = state::load(false) {
                alerts::notify(&s, true);
            }
        }
        result
    })
}

fn main() {
    let args: std::result::Result<Vec<_>, _> =
        env::args_os().skip(1).map(|a| a.into_string()).collect();
    if let Ok(words) = &args {
        match words.first().map(String::as_str) {
            Some(
                "session-start"
                | "session-env"
                | "pre-tool-use"
                | "guard-main-checkout"
                | "check-main-checkout"
                | "statusline",
            ) => std::process::exit(client::run(words)),
            Some("watch-pipeline") => std::process::exit(watch::run(&words[1..])),
            Some("admit-review" | "admit-claude") => {
                let controller = if words[0] == "admit-claude" {
                    admission_claude::run
                } else {
                    admission::run
                };
                match controller(&words[1..]) {
                    Ok(value) => println!("{value}"),
                    Err(reason) => {
                        eprintln!("{}", json!({"accepted":false,"reason":reason}));
                        std::process::exit(1)
                    }
                }
                return;
            }
            Some("subagent-stop")
                if (words.len() == 2 && words[1] == "--admission")
                    || (words.len() == 1
                        && env::var("DELIVER_CLAUDE_ADMISSION").as_deref() == Ok("1")) =>
            {
                std::process::exit(admission::observe())
            }
            Some("metrics" | "deliver-metrics") => {
                if words[1..]
                    .iter()
                    .any(|arg| matches!(arg.as_str(), "-h" | "--help"))
                {
                    println!("Usage: deliver-engine metrics [--since DATE] [--until DATE] [--labels FILE] [--usage JSONL] [--codex-rollout JSONL]\n       deliver-engine metrics --token-manifest FILE [--since DATE] [--until DATE]");
                    return;
                }
                match metrics::run(&words[1..]) {
                    Ok(report) => println!("{report:#}"),
                    Err(error) => {
                        eprintln!("deliver-metrics: error: {error}");
                        std::process::exit(2)
                    }
                }
                return;
            }
            Some("notify-gate") => {
                if let Err(reason) = alerts::cli(&words[1..]) {
                    eprintln!("{reason}");
                    std::process::exit(1);
                }
                return;
            }
            Some("merge-review-reports") => {
                if let Err(reason) = review::merge_cli(&words[1..]) {
                    eprintln!("{reason}");
                    std::process::exit(1);
                }
                return;
            }
            Some("validate-review-json") => std::process::exit(review_stop::validate(&words[1..])),
            Some("subagent-stop") if words.len() == 1 => std::process::exit(review_stop::hook()),
            _ => (),
        }
        if let [command, host] = words.as_slice() {
            if command == "chat-gate" {
                if let Some(output) = chat::hook::run(host) {
                    println!("{output}");
                }
                return;
            }
        }
        if words.first().is_some_and(|s| s == "lint-spec") {
            std::process::exit(lint::cli(&words[1..]).unwrap_or_else(|error| {
                eprintln!("{error}");
                2
            }));
        }
    }
    let mut note = None;
    let compact = args.as_ref().is_ok_and(|args| {
        args.iter()
            .take_while(|a| *a != "--")
            .any(|a| a == "--compact")
    });
    // The standalone #106 utilities have a minimal error envelope.
    let standalone = args.as_ref().is_ok_and(|words| {
        matches!(
            words
                .iter()
                .find(|word| !word.starts_with("--"))
                .map(String::as_str),
            Some("snapshot" | "validate-state")
        )
    });
    let batch = args.as_ref().is_ok_and(|words| {
        words
            .iter()
            .find(|word| !word.starts_with("--"))
            .is_some_and(|word| word == "reconcile")
            && words.iter().any(|word| word == "--all")
    });
    match args
        .map_err(|_| "invalid_argument".into())
        .and_then(|a| run(&a, &mut note))
    {
        Ok(v) => {
            println!("{v}");
            if batch && v["errors"].as_array().is_some_and(|a| !a.is_empty()) {
                std::process::exit(1)
            }
        }
        Err(reason) if reason.starts_with("usage: deliver-engine ") => {
            eprintln!("{reason}");
            std::process::exit(2)
        }
        Err(reason) => {
            let error = if standalone {
                json!({"accepted":false,"reason":reason})
            } else {
                guidance::error(&reason, compact, note)
            };
            eprintln!("{error}");
            std::process::exit(1)
        }
    }
}

#[test]
#[ignore = "isolated publication transcript replay"]
fn publication_replay() {
    let args: Vec<String> = serde_json::from_reader(std::io::stdin()).unwrap();
    let result =
        run(&args, &mut None).unwrap_or_else(|reason| serde_json::json!({"reason":reason}));
    println!("PUBLICATION {result}");
}
