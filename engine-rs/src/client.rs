//! Claude SessionStart, PreToolUse and statusLine. No shell evaluation.
use crate::{profile, workspace, Result};
use serde_json::{json, Value};
use std::{
    env,
    fs::OpenOptions,
    io::{ErrorKind, Read, Write},
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::{Path, PathBuf},
    time::SystemTime,
};

fn input() -> Result<Value> {
    let mut raw = String::new();
    std::io::stdin()
        .read_to_string(&mut raw)
        .map_err(|_| "invalid hook input")?;
    profile::strict(&raw)
        .filter(Value::is_object)
        .ok_or("invalid hook input".into())
}

fn session() -> std::io::Result<()> {
    let Some(path) = env::var_os("CLAUDE_ENV_FILE").filter(|s| !s.is_empty()) else {
        return Ok(());
    };
    let Ok(data) = input() else { return Ok(()) };
    let Some(id) = data["session_id"].as_str().filter(|s| {
        !s.is_empty()
            && s.bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"._-".contains(&c))
    }) else {
        return Ok(());
    };
    let mut file = OpenOptions::new()
        .append(true)
        .create(true)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)?;
    if !file.metadata()?.is_file() {
        return Err(ErrorKind::InvalidInput.into());
    }
    file.write_all(format!("export DELIVER_SESSION_ID={id}\n").as_bytes())
}

struct Progress {
    root: PathBuf,
    time: i64,
    data: Value,
}

fn progress(root: &Path, now: i64, max_age: i64) -> Result<Option<Progress>> {
    let path = root.join(".agents/deliver/progress.json");
    let err = "cannot verify deliver progress";
    let mut file = match workspace::regular_pinned(&path) {
        Ok(f) => f,
        Err(e) if e.kind() == ErrorKind::NotFound => return Ok(None),
        Err(_) => return Err(err.into()),
    };
    let time = file.metadata().map_err(|_| err)?.mtime();
    if time <= 0 || now.saturating_sub(time) >= max_age {
        return Ok(None);
    }
    let mut raw = String::new();
    file.read_to_string(&mut raw).map_err(|_| err)?;
    let data = profile::strict(&raw).filter(Value::is_object).ok_or(err)?;
    if data["done"] == true || data["done"] == "true" {
        return Ok(None);
    }
    Ok(Some(Progress {
        root: root.to_owned(),
        time,
        data,
    }))
}

fn trees(dir: &Path) -> Result<Vec<PathBuf>> {
    let raw = workspace::git(dir, &["worktree", "list", "--porcelain", "-z"])?;
    let roots: Vec<_> = raw
        .split('\0')
        .filter_map(|s| s.strip_prefix("worktree "))
        .map(PathBuf::from)
        .collect();
    if roots.is_empty() || roots.iter().any(|r| !r.is_absolute()) {
        return Err("invalid git worktree list".into());
    }
    Ok(roots)
}

fn active(roots: &[PathBuf], sid: Option<&str>, local: Option<&Path>) -> Result<Option<Progress>> {
    let now = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .map_err(|_| "invalid clock")?
        .as_secs() as i64;
    let age = env::var("DELIVER_FLOW_MAX_AGE_SECONDS")
        .ok()
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "43200".into())
        .parse()
        .map_err(|_| "invalid flow age")?;
    let mut best: Option<Progress> = None;
    for root in roots {
        let p = match progress(root, now, age) {
            Ok(Some(p)) => p,
            Ok(None) => continue,
            Err(_) if sid.is_none() => continue,
            Err(e) => return Err(e),
        };
        if let Some(id) = sid {
            if p.data["session_id"] != id
                && !p.data["child_session_ids"]
                    .as_array()
                    .is_some_and(|a| a.iter().any(|v| v == id))
            {
                continue;
            }
        }
        if local == Some(root.as_path()) {
            return Ok(Some(p));
        }
        if best.as_ref().is_none_or(|b| p.time > b.time) {
            best = Some(p)
        }
    }
    Ok(best)
}

// Resolve existing components, including links, before processing .. in a
// not-yet-created suffix. Inspect the nearest real directory with Git.
fn resolve(path: &Path) -> Result<PathBuf> {
    use std::path::Component;
    let mut dest = PathBuf::new();
    for part in path.components() {
        match part {
            Component::ParentDir => {
                dest.pop();
            }
            Component::CurDir => (),
            _ => {
                dest.push(part);
                match dest.symlink_metadata() {
                    Ok(m) if m.is_symlink() => {
                        dest = dest.canonicalize().map_err(|_| "unresolved target link")?
                    }
                    Err(e) if e.kind() != ErrorKind::NotFound => {
                        return Err("unreadable target".into())
                    }
                    _ => (),
                }
            }
        }
    }
    Ok(dest)
}

fn check(name: &str, sid: &str, cwd: &str) -> Result<Option<String>> {
    if name.is_empty() || sid.is_empty() {
        return Err("missing target or session".into());
    }
    let path = env::current_dir()
        .map_err(|_| "missing current directory")?
        .join(cwd)
        .join(name);
    // A writer may replace the link itself or follow it. Check both destinations.
    if path.is_symlink() {
        let parent = resolve(path.parent().ok_or("missing parent")?)?;
        if let Some(reason) = decision(&parent.join(path.file_name().ok_or("invalid link")?), sid)?
        {
            return Ok(Some(reason));
        }
    }
    decision(&resolve(&path)?, sid)
}

// Progress is a derived view. A crash can leave it missing, stale or
// referring to the previous session after the state commit.
fn active_state(root: &Path, sid: &str) -> Result<bool> {
    let err = "cannot verify deliver state";
    // A worker with a separate HOME must not infer that a reserved worktree
    // is idle from the absence of the coordinator's private queue.
    let (path, claim) = if let Some(id) = crate::ready::worktree_id(root) {
        let (path, assignment) = crate::ready::recorded(root, id)?.ok_or(err)?;
        match assignment["status"].as_str() {
            Some("claimed") => (path, Some(assignment)),
            Some("needs-human" | "pr-ready") => return Ok(false),
            _ => return Err(err.into()),
        }
    } else {
        (root.join(".agents/deliver/state.json"), None)
    };
    let mut file = match workspace::regular_pinned(&path) {
        Ok(f) => f,
        Err(e) if claim.is_none() && e.kind() == ErrorKind::NotFound => return Ok(false),
        Err(_) => return Err(err.into()),
    };
    let mut raw = String::new();
    file.read_to_string(&mut raw).map_err(|_| err)?;
    let mut data = profile::strict(&raw).filter(Value::is_object).ok_or(err)?;
    if claim.is_none()
        && (data["version"] == 1
            || (data.get("version").is_none() && data.get("current_step").is_some()))
    {
        return Ok(false);
    }
    crate::state::verify(&mut data).map_err(|_| err)?;
    if let Some(a) = claim {
        if data["claim"] != crate::ready::flow::binding(&a)
            || data["branch"] != a["branch"]
            || a.get("flow_id").is_some_and(|id| id != &data["flow_id"])
            || data["session_id"].as_str().is_none_or(str::is_empty)
        {
            return Err(err.into());
        }
    }
    if data["worktree"] != json!(root) || data["mode"] != "enforce" {
        return Err(err.into());
    }
    Ok(data["session_id"] == sid && !matches!(data["step"].as_str(), Some("done" | "aborted")))
}

fn decision(target: &Path, sid: &str) -> Result<Option<String>> {
    let dir = target
        .ancestors()
        .find(|p| !p.is_symlink() && p.is_dir())
        .ok_or("invalid target")?;
    let roots = match trees(dir) {
        Ok(v) => v,
        Err(_)
            if crate::doctor::which("git").is_some()
                && !dir
                    .ancestors()
                    .any(|p| p.join(".git").symlink_metadata().is_ok()) =>
        {
            return Ok(None)
        }
        Err(e) => return Err(e),
    };
    let main = roots[0]
        .canonicalize()
        .map_err(|_| "missing main checkout")?;
    let Ok(rel) = target.strip_prefix(&main) else {
        return Ok(None);
    };
    if [".agents/worktrees", ".claude/worktrees", ".git"]
        .iter()
        .any(|d| rel.starts_with(d))
    {
        return Ok(None);
    }
    let mut protected = None;
    for root in roots.iter().skip(1) {
        if active_state(root, sid)? {
            protected = Some(root.clone());
            break;
        }
    }
    let worktree = match protected {
        Some(root) => root,
        None => match active(&roots, Some(sid), None)? {
            Some(flow) if flow.root != main => flow.root,
            _ => return Ok(None),
        },
    };
    Ok(Some(format!(
        "Blocked by deliver worktree guard: active flow for this session is isolated in worktree {}. Write to {} instead of main checkout {}.",
        worktree.display(),worktree.join(rel).display(),main.display()
    )))
}

fn guard(kimi: bool) -> Result<()> {
    let data = input()?;
    let tool = &data["tool_input"];
    let path = if kimi {
        if data["hook_event_name"] != "PreToolUse"
            || !matches!(data["tool_name"].as_str(), Some("Write" | "Edit"))
            || !data["cwd"]
                .as_str()
                .is_some_and(|p| Path::new(p).is_absolute())
        {
            return Err("invalid Kimi write event".into());
        }
        tool["path"].as_str().ok_or("missing Kimi path")?
    } else {
        tool["file_path"]
            .as_str()
            .or_else(|| tool["notebook_path"].as_str())
            .unwrap_or("")
    };
    if let Some(reason) = check(
        path,
        data["session_id"].as_str().unwrap_or(""),
        data["cwd"].as_str().unwrap_or(""),
    )? {
        if kimi {
            return Err(reason);
        }
        println!(
            "{}",
            json!({"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":reason}})
        );
    }
    Ok(())
}

fn clean(s: &str) -> String {
    s.chars().filter(|c| !c.is_control()).collect()
}

fn statusline() {
    let data = input().unwrap_or_default();
    let dir = data["workspace"]["current_dir"]
        .as_str()
        .or_else(|| data["cwd"].as_str())
        .filter(|s| !s.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| env::current_dir().unwrap_or_default());
    let model = clean(data["model"]["display_name"].as_str().unwrap_or(""));
    let branch = clean(&workspace::git(&dir, &["branch", "--show-current"]).unwrap_or_default());
    let (reset, dim, cyan, sep) = ("\x1b[0m", "\x1b[2m", "\x1b[36m", "\x1b[2m · \x1b[0m");
    if !model.is_empty() {
        print!("\x1b[35m{model}{reset}{sep}")
    }
    print!(
        "{cyan}{}{reset}",
        clean(dir.to_string_lossy().rsplit('/').next().unwrap_or(""))
    );
    if !branch.is_empty() {
        print!("{sep}\x1b[32m{branch}{reset}")
    }
    println!();
    let Ok(top) = workspace::git(&dir, &["rev-parse", "--show-toplevel"]) else {
        return;
    };
    let Ok(roots) = trees(&dir) else { return };
    let Ok(Some(p)) = active(&roots, None, Some(Path::new(&top))) else {
        return;
    };
    let flow = clean(p.data["flow"].as_str().unwrap_or("deliver"));
    let steps = p.data["steps"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default();
    let n = steps.len();
    let cur = p.data["current"].as_u64().unwrap_or_default() as usize;
    let step = clean(
        cur.checked_sub(1)
            .and_then(|i| steps.get(i))
            .and_then(Value::as_str)
            .unwrap_or(""),
    );
    let note = clean(p.data["note"].as_str().unwrap_or(""));
    let bar: String = (1..=n)
        .map(|i| {
            if i < cur {
                '●'
            } else if i == cur {
                '◉'
            } else {
                '○'
            }
        })
        .collect();
    if step.starts_with("your") {
        print!("\x1b[33m⏸ {flow}{reset} {bar} \x1b[33m[{cur}/{n}] {step} — ждёт тебя{reset}");
    } else {
        print!("{cyan}▶ {flow}{reset} {bar} [{cur}/{n}] {step}");
    }
    if !note.is_empty() {
        print!("{sep}{dim}{note}{reset}")
    }
    if p.root != Path::new(&top) {
        print!(
            "{dim} ({}){reset}",
            clean(p.root.file_name().and_then(|n| n.to_str()).unwrap_or(""))
        );
    }
    println!();
}

pub fn run(args: &[String]) -> i32 {
    let result = match args[0].as_str() {
        "session-env" | "session-start" => {
            session().map_err(|_| "cannot append Claude session".to_owned())
        }
        "guard-main-checkout" | "pre-tool-use" => guard(args.get(1).is_some_and(|a| a == "kimi")),
        "check-main-checkout" => {
            let arg = |i: usize| args.get(i).map_or("", String::as_str);
            match check(arg(1), arg(2), arg(3)) {
                Ok(Some(reason)) => {
                    println!("{reason}");
                    return 2;
                }
                Ok(None) => Ok(()),
                Err(e) => Err(e),
            }
        }
        "statusline" => {
            statusline();
            Ok(())
        }
        _ => unreachable!(),
    };
    if let Err(why) = result {
        eprintln!("Deliver: {why}");
        return 2;
    }
    0
}
