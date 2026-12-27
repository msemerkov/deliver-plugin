//! Shared profile preview and initialization plan.
use crate::{
    analysis,
    canonical::{digest, document},
    config,
    gate::{entries, git},
    initialize, migration, profile, routes, state, storage, view, workspace, Result,
};
use serde_json::{json, Value};
use std::{
    env, fs,
    io::{self, IsTerminal, Write},
    os::unix::fs::{DirBuilderExt, MetadataExt},
    path::{Path, PathBuf},
};

fn parse(args: &[&str], shadow: bool) -> Result<(Value, bool)> {
    let mut req = json!({"command":args[0],"shadow":shadow,"config":null,"route":null,"klass":null,"order":"code-first","base":null,"diff_base":null,"host":"unknown","data_class":"live","forge":null});
    if args[0] == "migrate" {
        req["from_step"] = Value::Null;
    }
    let mut approve = false;
    let mut it = args[1..].iter().copied();
    while let Some(arg) = it.next() {
        if arg == "--approve" && args[0] == "profile" {
            approve = true;
            continue;
        }
        let (key, value) = match arg.split_once('=') {
            Some(pair) => pair,
            None => (
                arg,
                it.next()
                    .filter(|v| !v.starts_with("--"))
                    .ok_or("invalid_argument")?,
            ),
        };
        let key = match key {
            "--from-step" if args[0] == "migrate" => "from_step",
            "--config" => "config",
            "--route" => "route",
            "--class" => "klass",
            "--order" => "order",
            "--base" => "base",
            "--diff-base" => "diff_base",
            "--host"
                if matches!(
                    value,
                    "unknown" | "local" | "test" | "kimi-code" | "codex" | "claude" | "antigravity"
                ) =>
            {
                "host"
            }
            "--forge" if matches!(value, "github" | "gitlab") => "forge",
            "--data-class" if matches!(value, "eval" | "fixture" | "live") => "data_class",
            _ => return Err("invalid_argument".into()),
        };
        req[key] = json!(value);
    }
    if approve && shadow {
        return Err("enforce_only".into());
    }
    if req["config"].is_null() {
        return Err("invalid_config".into());
    }
    Ok((req, approve))
}

fn receipt() -> Result<PathBuf> {
    let common = PathBuf::from(git(&["rev-parse", "--git-common-dir"])?)
        .canonicalize()
        .map_err(|_| "unsafe_profile_receipt")?;
    let m = common.metadata().map_err(|_| "unsafe_profile_receipt")?;
    let key = digest(&json!([common, m.dev(), m.ino()]));
    let mut path = env::home_dir()
        .ok_or("unsafe_profile_receipt")?
        .canonicalize()
        .map_err(|_| "unsafe_profile_receipt")?;
    for part in [".config", "deliver", "profiles", &format!("{key}.json")] {
        path.push(part);
        if path.is_symlink() {
            return Err("unsafe_profile_receipt".into());
        }
    }
    if path.exists() && !path.is_file() {
        return Err("unsafe_profile_receipt".into());
    }
    Ok(path)
}

fn consent(plan: &mut Value, approve: bool) -> Result<()> {
    let Some(hash) = plan["commands_digest"].as_str() else {
        plan["approval"] = json!("not_required");
        return Ok(());
    };
    let path = receipt()?;
    let record = json!({"commands_digest":hash});
    let authorized = workspace::read_regular(&path)
        .ok()
        .and_then(|b| serde_json::from_slice::<Value>(&b).ok())
        .as_ref()
        == Some(&record);
    if !authorized {
        plan["approval"] = json!("required");
        if !approve {
            return Ok(());
        }
        if !io::stdin().is_terminal() || !io::stderr().is_terminal() {
            return Err("operator_terminal_required".into());
        }
        let challenge = format!(
            "approve {}",
            &record["commands_digest"].as_str().unwrap()[..12]
        );
        let mut terminal = io::stderr().lock();
        writeln!(terminal,"{}\nVerify all commands and the scripts they run. Type to approve this repository plan:\n{challenge}",document(plan,true)).map_err(|_|"operator_terminal_required")?;
        let mut line = String::new();
        io::stdin()
            .read_line(&mut line)
            .map_err(|_| "confirmation_mismatch")?;
        if line.strip_suffix('\n').unwrap_or(&line) != challenge {
            return Err("confirmation_mismatch".into());
        }
        if receipt()? != path {
            return Err("unsafe_profile_receipt".into());
        }
        fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(path.parent().unwrap())
            .map_err(|_| "unsafe_profile_receipt")?;
        storage::atomic(&path, &record)?;
    }
    plan["approval"] = json!("approved");
    Ok(())
}

fn merge(cfg: &mut Value, mut rows: Vec<Value>) -> Result<()> {
    if !rows.is_empty() {
        for row in config::checks(cfg, false, false)? {
            if let Some(slot) = rows.iter_mut().find(|r| r["id"] == row["id"]) {
                *slot = row
            } else {
                rows.push(row)
            }
        }
        for k in ["build", "test", "coverage"] {
            cfg.as_object_mut().unwrap().remove(k);
        }
        cfg["local_checks"] = Value::Array(rows);
    }
    Ok(())
}

fn resolve(req: &Value, approve: bool) -> Result<(Value, Value)> {
    let file = req["config"].as_str().unwrap();
    let bytes = workspace::read_regular(Path::new(file)).map_err(|e| {
        if e.kind() == io::ErrorKind::NotFound {
            format!("[Errno 2] No such file or directory: '{file}'")
        } else {
            "invalid_config".into()
        }
    })?;
    let task = profile::parse(std::str::from_utf8(&bytes).map_err(|_| "invalid_config")?)?;
    resolve_task(req, task, approve)
}

pub fn resolve_task(req: &Value, task: Value, approve: bool) -> Result<(Value, Value)> {
    if !task.is_object() {
        return Err("invalid_config".into());
    }
    let project = if req["command"] == "migrate" {
        json!({})
    } else {
        profile::load()?
    };
    let mut sources = json!({"required_checks":{},"local_checks":{}});
    let mut plan = json!({});
    for k in ["route", "base", "forge"] {
        let explicit = !req[k].is_null();
        plan[k] = if explicit {
            req[k].clone()
        } else {
            project[k].clone()
        };
        sources[k] = json!(if explicit {
            "task"
        } else if project.get(k).is_some() {
            "profile"
        } else {
            "default"
        });
    }
    let mut cfg = task.clone();
    let defaults = entries(&project)?;
    let needs_approval = !defaults.is_empty();
    merge(&mut cfg, defaults)?;
    let checks = config::validate(&cfg)?;
    let route = plan["route"].as_str().ok_or("invalid_route")?.to_owned();
    let order = req["order"].as_str().unwrap();
    routes::labels(&route, order)?;
    let class = req["klass"]
        .as_str()
        .filter(|v| !v.is_empty())
        .unwrap_or(if route == "light" { "patch" } else { "" });
    if !matches!(
        (route.as_str(), class),
        ("light", "patch")
            | ("spec" | "prototype-first", "minor" | "major")
            | ("contract-first", "major")
    ) {
        return Err("invalid_class".into());
    }
    if cfg["auto_publish"] == true && plan["forge"].is_null() {
        return Err("publication_forge_required".into());
    }
    if cfg.get("specs").is_none() {
        cfg["specs"] = json!([if route == "light" {
            ".agents/deliver/plan.md"
        } else {
            ".agents/deliver/spec.md"
        }])
    }
    if cfg["specs"].as_array().unwrap().is_empty()
        || route == "contract-first" && cfg["contracts"].as_array().is_none_or(Vec::is_empty)
    {
        return Err("spec_or_contract_paths_required".into());
    }
    if order == "tests-first"
        && cfg["expected_failure"]
            .as_str()
            .is_none_or(|s| s.trim().is_empty())
    {
        return Err("expected_failure_required".into());
    }
    config::regression(
        &cfg,
        &checks,
        order == "tests-first" && req["shadow"] != true,
    )?;
    let base = plan["base"]
        .as_str()
        .filter(|b| !b.is_empty() && !b.starts_with('-'))
        .ok_or("invalid_base")?;
    let reference = req["diff_base"].as_str().filter(|v| !v.is_empty());
    let sha = git(&[
        "rev-parse",
        "--verify",
        "--end-of-options",
        &format!("{}^{{commit}}", reference.unwrap_or(base)),
    ])?;
    config::ci(&cfg)?;
    let policy = json!(analysis::base_requirements(&sha)?);
    for (origin, names) in [
        ("profile", &project["required_checks"]),
        ("task", &task["required_checks"]),
        ("base", &policy),
    ] {
        for name in names.as_array().into_iter().flatten() {
            let key = name.as_str().unwrap();
            let origins = &mut sources["required_checks"][key];
            if origins.is_null() {
                *origins = json!([])
            }
            origins.as_array_mut().unwrap().push(json!(origin));
        }
    }
    if project["required_checks"]
        .as_array()
        .is_some_and(|a| !a.is_empty())
        || policy != json!([])
    {
        cfg["required_checks"] = json!(sources["required_checks"]
            .as_object()
            .unwrap()
            .keys()
            .collect::<Vec<_>>());
    }
    for (origin, data) in [("profile", &project), ("task", &task)] {
        for row in entries(data)? {
            sources["local_checks"][row["id"].as_str().unwrap()] = json!(origin);
        }
    }
    sources["diff_base"] = if reference.is_some() {
        json!("task")
    } else {
        sources["base"].clone()
    };
    sources["class"] = json!(if req["klass"].as_str().is_some_and(|v| !v.is_empty()) {
        "task"
    } else {
        "default"
    });
    sources["sensitive_paths"] = json!(if project.get("sensitive_paths").is_some() {
        "profile"
    } else {
        "default"
    });
    plan["sources"] = sources;
    plan["class"] = json!(class);
    plan["local_checks"] = Value::Array(checks);
    plan["required_checks"] = cfg.get("required_checks").cloned().unwrap_or(json!([]));
    plan["sensitive_paths"] = project.get("sensitive_paths").cloned().unwrap_or(json!([]));
    plan["diff_base"] = json!(sha);
    if needs_approval {
        plan["commands_digest"] = json!(digest(&plan["local_checks"]))
    }
    consent(&mut plan, approve)?;
    let mut s = view::select(&plan, "route class base forge diff_base local_checks");
    s["config"] = cfg;
    s["spec_order"] = req["order"].clone();
    if project != json!({}) {
        s["repository_profile"] = view::select(&plan, "sources sensitive_paths commands_digest")
    }
    Ok((s, plan))
}

pub fn run(args: &[&str], shadow: bool, compact: bool, root: &Path) -> Result<Value> {
    let (req, approve) = parse(args, shadow)?;
    if args[0] == "profile" {
        if env::current_dir().map_err(|_| "run_from_worktree_root")?
            != Path::new(&git(&["rev-parse", "--show-toplevel"])?)
        {
            return Err("run_from_worktree_root".into());
        }
        return Ok(resolve(&req, approve)?.1);
    }
    let _lock = storage::lock()?;
    let path = Path::new(if shadow {
        ".agents/deliver/shadow.json"
    } else {
        ".agents/deliver/state.json"
    });
    if path.is_symlink() {
        return Err("unsafe_state_file".into());
    }
    if args[0] == "migrate" {
        if shadow {
            return Err("state_exists_or_wrong_mode".into());
        }
        let (old, bytes) = state::migration_source()?;
        if old["version"] == 2 {
            if old.get("legacy_step").is_none() {
                return Err("expected_v1".into());
            }
            initialize::recover(path, &req)?;
            return view::next(&old, root, compact);
        }
        let legacy = migration::Legacy { old, bytes };
        let settings = legacy.settings(&req)?;
        let (s, _) = resolve(&settings, false)?;
        return initialize::create(s, &req, false, path, root, compact, Some(&legacy));
    }
    if path.try_exists().map_err(|_| "unsafe_state_file")? {
        initialize::recover(path, &req)?;
        return Err("state_exists_or_wrong_mode".into());
    }
    let (s, plan) = resolve(&req, false)?;
    initialize::create(
        s,
        &req,
        plan["approval"] == "required",
        path,
        root,
        compact,
        None,
    )
}
