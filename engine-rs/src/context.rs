//! Context writes share Python's engine.lock, including the usage checkpoint.
use crate::{
    budget,
    canonical::{digest, document},
    gate, guidance,
    state::{self, field},
    storage::{atomic, lock},
    workspace, Result,
};
use serde_json::{json, Value};
use std::{
    collections::HashSet,
    fs,
    io::{self, Read},
    os::unix::fs::{DirBuilderExt, MetadataExt},
    path::{Path, PathBuf},
};

fn error(e: io::Error) -> String {
    e.to_string()
}

pub fn artifact(name: &str) -> Result<PathBuf> {
    let dir = workspace::safe_relative(".agents/deliver/handoffs")?;
    if let Err(e) = fs::DirBuilder::new().mode(0o700).create(&dir) {
        if e.kind() != io::ErrorKind::AlreadyExists || !dir.is_dir() {
            return Err(error(e));
        }
    }
    workspace::safe_relative(&format!(".agents/deliver/handoffs/{name}"))
}

#[derive(Default)]
pub struct Options<'a> {
    role: &'a str,
    consumer: &'a str,
    refresh: bool,
    paths: Vec<&'a str>,
    limit: Option<i64>,
    used: Option<i64>,
}
impl<'a> Options<'a> {
    fn parse(args: &[&'a str]) -> Result<Self> {
        let read = args[0] == "read";
        let mut opt = Self {
            role: "orchestrator",
            ..Self::default()
        };
        let mut consumer_given = false;
        let mut iter = args[1..].iter().copied();
        while let Some(arg) = iter.next() {
            if read && arg == "--" {
                opt.paths.extend(iter);
                break;
            }
            if read && arg == "--refresh" {
                opt.refresh = true;
                continue;
            }
            if read && !arg.starts_with("--") {
                opt.paths.push(arg);
                continue;
            }
            let (key, val) = if let Some(pair) = arg.split_once('=') {
                pair
            } else {
                (arg, iter.next().ok_or("invalid_context_request")?)
            };
            match key {
                "--role" if !read => opt.role = val.strip_prefix("deliver-").unwrap_or(val),
                "--consumer" if read => {
                    consumer_given = true;
                    opt.consumer = val
                }
                "--budget" => opt.limit = Some(val.parse().map_err(|_| "invalid_context_budget")?),
                "--used" => opt.used = Some(val.parse().map_err(|_| "invalid_context_budget")?),
                _ => return Err("invalid_context_request".into()),
            }
        }
        if read && (!consumer_given || opt.paths.is_empty()) {
            let missing = match (consumer_given, opt.paths.is_empty()) {
                (false, true) => "--consumer, paths",
                (false, false) => "--consumer",
                _ => "paths",
            };
            return Err(format!(
                "usage: deliver-engine read [-h] --consumer CONSUMER [--refresh]
                           [--budget BUDGET] [--used USED] [--compact]
                           paths [paths ...]
deliver-engine read: error: the following arguments are required: {missing}"
            ));
        }
        Ok(opt)
    }
    pub fn estimate(&self, result: &mut Value, default: i64, extra: u64) -> Result<()> {
        let limit = self.limit.unwrap_or(default);
        if limit <= 0 || self.used.unwrap_or(0) < 0 {
            return Err("invalid_context_budget".into());
        }
        let size = (document(result, false).len() as u64)
            .checked_add(extra)
            .ok_or("invalid_context_budget")?;
        let estimate = size.div_ceil(3);
        result["context_budget"] =
            json!({"limit":limit,"estimated_tokens":estimate,"observed_tokens":self.used});
        if estimate + self.used.unwrap_or(0) as u64 > limit as u64 {
            result["warnings"]
                .as_array_mut()
                .unwrap()
                .push(json!("context_budget_exceeded"))
        }
        Ok(())
    }
}

fn bound_state(note: &mut Option<Value>) -> Result<Value> {
    let mut s = state::load(false)?;
    require_budget(&mut s, Path::new(".agents/deliver/state.json"), note)?;
    if s["mode"] != "enforce"
        || !regex::Regex::new(r"^[A-Za-z0-9_-]{1,128}$")
            .unwrap()
            .is_match(field(&s, "flow_id")?)
        || state::load(false)? != s
    {
        return Err("unbound_context".into());
    }
    Ok(s)
}

fn text(name: &str) -> Result<Vec<u8>> {
    let path = workspace::safe_relative(name)?;
    if !matches!(
        name,
        ".agents/deliver/profile.md" | ".agents/deliver/spec.md" | ".agents/deliver/plan.md"
    ) && (name.split('/').any(|p| {
        matches!(
            p.to_ascii_lowercase().as_str(),
            ".git" | ".ssh" | ".aws" | ".gnupg" | ".codex" | ".agents" | ".claude"
        )
    }) || gate::git(&[
        "ls-files",
        "-co",
        "--exclude-standard",
        "--",
        &format!(":(literal){name}"),
    ])?
    .is_empty())
    {
        return Err("private_or_ignored_file".into());
    }
    let unsafe_file = "unsafe_context_file";
    let secret = regex::Regex::new(
        r"(?i)^(\.env($|\.)|\.netrc|\.npmrc|id_rsa|id_ed25519|credentials|secrets?\.)",
    )
    .unwrap();
    if secret.is_match(name.rsplit('/').next().unwrap())
        || matches!(
            path.extension()
                .and_then(|p| p.to_str())
                .unwrap_or("")
                .to_ascii_lowercase()
                .as_str(),
            "pem" | "key" | "p12" | "pfx"
        )
    {
        return Err(unsafe_file.into());
    }
    let file = workspace::regular(&path).map_err(|_| unsafe_file)?;
    if file.metadata().map_err(error)?.nlink() != 1 {
        return Err(unsafe_file.into());
    }
    const MAX: usize = 512 * 1024;
    let mut raw = Vec::new();
    file.take((MAX + 1) as u64)
        .read_to_end(&mut raw)
        .map_err(error)?;
    if raw.len() > MAX || raw.contains(&0) {
        return Err("use_targeted_read_for_large_or_binary_file".into());
    }
    Ok(raw)
}

fn decode(raw: &[u8]) -> Result<&str> {
    std::str::from_utf8(raw).map_err(|e| {
        let i = e.valid_up_to();
        let len = e.error_len().unwrap_or(raw.len() - i);
        let what = if len == 1 {
            format!("byte 0x{:02x} in position {i}", raw[i])
        } else {
            format!("bytes in position {i}-{}", i + len - 1)
        };
        let why = if e.error_len().is_none() {
            "unexpected end of data"
        } else if (0xc2..=0xf4).contains(&raw[i]) {
            "invalid continuation byte"
        } else {
            "invalid start byte"
        };
        format!("'utf-8' codec can't decode {what}: {why}")
    })
}

fn read(s: &Value, opt: &Options) -> Result<Value> {
    if opt.paths.is_empty()
        || !regex::Regex::new(r"^[A-Za-z0-9_.-]{1,128}$")
            .unwrap()
            .is_match(opt.consumer)
    {
        return Err("invalid_context_request".into());
    }
    let id = digest(&json!([s["flow_id"], s["session_id"], opt.consumer]));
    let path = artifact(&format!("reads-{id}.json"))?;
    let mut seen: Value = workspace::read_regular(&path)
        .ok()
        .and_then(|bytes| serde_json::from_slice(&bytes).ok())
        .filter(Value::is_object)
        .unwrap_or_else(|| json!({}));
    let mut files = Vec::new();
    let mut unique = HashSet::new();
    for &name in &opt.paths {
        if !unique.insert(name) {
            continue;
        }
        let raw = text(name)?;
        let key = digest(&json!(name));
        let checksum = gate::hash(&raw);
        let unchanged = !opt.refresh && seen[&key] == checksum;
        let mut item = json!({"path":name,"sha256":checksum,"unchanged":unchanged});
        if !unchanged {
            item["text"] = json!(decode(&raw)?)
        }
        seen[key] = json!(checksum);
        files.push(item);
    }
    let mut out =
        json!({"flow_id":s["flow_id"],"revision":s["revision"],"files":files,"warnings":[]});
    opt.estimate(&mut out, 40000, 0)?;
    atomic(&path, &seen)?;
    Ok(out)
}

pub fn run(args: &[&str], root: &Path, compact: bool, note: &mut Option<Value>) -> Result<Value> {
    let opt = Options::parse(args)?;
    let _lock = lock()?;
    let s = bound_state(note)?;
    if args[0] == "read" {
        read(&s, &opt)
    } else {
        crate::handoff::brief(&s, root, opt.role, &opt, compact)
    }
}

pub fn require_budget(s: &mut Value, path: &Path, note: &mut Option<Value>) -> Result<()> {
    let mut stamp = digest(s);
    checkpoint(s, path, note, &mut stamp)
}

pub fn checkpoint(
    s: &mut Value,
    path: &Path,
    note: &mut Option<Value>,
    stamp: &mut String,
) -> Result<()> {
    if s["config"].get("task_budget").is_some() {
        let mut sample = None;
        let status = budget::evaluate(s, &mut sample)?;
        if let Some(value) = sample {
            s["budget_sample"] = value;
            let next = digest(s);
            s["checksum"] = json!(next);
            crate::storage::atomic_checked(path, s, || {
                if digest(&state::load(s["mode"] == "shadow")?) != *stamp {
                    return Err("stale_revision".into());
                }
                Ok(())
            })?;
            *stamp = next;
            s.as_object_mut().unwrap().remove("checksum");
        }
        if status["paused"] == true {
            *note = Some(guidance::pause(&status));
            return Err(
                "task_budget_paused: inspect next, refresh usage, extend-budget or abort".into(),
            );
        }
    }
    Ok(())
}
