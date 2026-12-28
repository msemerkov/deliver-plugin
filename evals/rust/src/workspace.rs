use crate::{canonical::digest, Result};
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, HashSet};
use std::fs::{self, File, Metadata, OpenOptions};
use std::io::{self, Read};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

fn git(root: &Path, args: &[&str]) -> Result<String> {
    let error = || format!("git_{}_failed", args[0]);
    let mut cmd = Command::new("git");
    // Never inherit a Git trace destination, worktree override or alternate index.
    for key in std::env::vars_os().map(|(key, _)| key) {
        if key.as_encoded_bytes().starts_with(b"GIT_") {
            cmd.env_remove(key);
        }
    }
    let p = cmd
        .current_dir(root)
        .args(["--no-optional-locks", "-c", "core.fsmonitor=false"])
        .args(args)
        .env("GIT_ALLOW_PROTOCOL", "")
        .env("GIT_NO_LAZY_FETCH", "1")
        .env("GIT_TERMINAL_PROMPT", "0")
        .stdin(Stdio::null())
        .output()
        .map_err(|_| error())?;
    if !p.status.success() {
        return Err(error());
    }
    let mut text = String::from_utf8(p.stdout).map_err(|_| "unsupported_path_encoding")?;
    if text.ends_with('\n') {
        text.pop();
    }
    Ok(text)
}

fn cwd() -> Result<PathBuf> {
    std::env::current_dir().map_err(|_| "workspace_unavailable".into())
}

pub fn identity() -> Result<Value> {
    let here = cwd()?;
    let output = git(
        &here,
        &["rev-parse", "--show-toplevel", "--abbrev-ref", "HEAD"],
    )?;
    let (top, branch) = output.rsplit_once('\n').ok_or("git_rev-parse_failed")?;
    if Path::new(top) != here {
        return Err("run_from_worktree_root".into());
    }
    let trees = git(&here, &["worktree", "list", "--porcelain", "-z"])?;
    let main = trees
        .split('\0')
        .next()
        .and_then(|v| v.strip_prefix("worktree "))
        .ok_or("git_worktree_failed")?;
    let main = Path::new(main)
        .canonicalize()
        .map_err(|_| "workspace_unavailable")?;
    if main == here {
        return Err("linked_worktree_required".into());
    }
    if Path::new(".agents").is_symlink() || Path::new(".agents/deliver").is_symlink() {
        return Err("unsafe_state_directory".into());
    }
    if branch == "HEAD" {
        return Err("git_symbolic-ref_failed".into());
    }
    Ok(json!({"worktree":here,"main":main,"branch":branch}))
}

fn regular(path: &Path) -> io::Result<File> {
    let f = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)?;
    if !f.metadata()?.is_file() {
        return Err(io::ErrorKind::InvalidData.into());
    }
    Ok(f)
}

pub fn read_regular(path: &Path) -> io::Result<Vec<u8>> {
    let mut bytes = Vec::new();
    regular(path)?.read_to_end(&mut bytes)?;
    Ok(bytes)
}

struct Cache {
    keys: HashSet<[u8; 32]>,
    stamp: Metadata,
}

fn ns(secs: i64, nanos: i64) -> i128 {
    i128::from(secs) * 1_000_000_000 + i128::from(nanos)
}

impl Cache {
    fn load(s: &Value) -> Option<Self> {
        if s["step"] == "publish" {
            return None;
        }
        let expected = s["fingerprint_cache"].as_str()?;
        let mut f = regular(Path::new(".agents/deliver/fingerprints.bin")).ok()?;
        let stamp = f.metadata().ok()?;
        let mut bytes = Vec::new();
        f.read_to_end(&mut bytes).ok()?;
        if bytes.len() % 32 != 0 || format!("{:x}", Sha256::digest(&bytes)) != expected {
            return None;
        }
        let keys = bytes
            .chunks_exact(32)
            .map(|k| k.try_into().unwrap())
            .collect();
        Some(Self { keys, stamp })
    }

    fn matches(&self, path: &Path, record: &str, m: &Metadata, old: &str) -> bool {
        let ct = ns(m.ctime(), m.ctime_nsec());
        let mt = ns(m.mtime(), m.mtime_nsec());
        if self.stamp.dev() != m.dev()
            || m.ctime_nsec() == 0
            || ct >= ns(self.stamp.mtime(), self.stamp.mtime_nsec())
        {
            return false;
        }
        let fields = format!(
            "{}\0{record}\0{}:{}:{}:{}:{ct}:{mt}:{old}",
            path.display(),
            m.dev(),
            m.ino(),
            m.mode(),
            m.size()
        );
        let key: [u8; 32] = Sha256::digest(fields.as_bytes()).into();
        self.keys.contains(&key)
    }
}

fn fingerprint(path: &Path, m: &Metadata, buffer: &mut [u8]) -> Result<String> {
    if m.is_symlink() {
        let target = fs::read_link(path).map_err(|_| "readlink_failed")?;
        return Ok(format!(
            "link:{}",
            target.to_str().ok_or("unsupported_path_encoding")?
        ));
    }
    if !m.is_file() {
        return Err(format!("unsupported_file:{}", path.display()));
    }
    let mut file = regular(path).map_err(|_| "read_failed")?;
    let mut hash = Sha256::new();
    loop {
        let n = file.read(buffer).map_err(|_| "read_failed")?;
        if n == 0 {
            break;
        }
        hash.update(&buffer[..n]);
    }
    Ok(format!("{}:{:x}", m.mode() & 0o777, hash.finalize()))
}

// A matrix can only describe the live checkout if both the product and
// the separately bound spec/contract files still match the GREEN event.
pub fn evidence_matches(s: &Value, proof: &Value) -> Result<bool> {
    let root = cwd()?;
    let tree = checkout(&root, None, &Value::Null)?;
    if digest(&tree["files"]) != s["snapshot"] || proof["snapshot"] != s["snapshot"] {
        return Ok(false);
    }
    let mut buffer = vec![0; 131072];
    for (group, key) in [("specs", "spec_hash"), ("contracts", "contract_hash")] {
        let mut files = Map::new();
        if let Some(paths) = s["config"].get(group) {
            for v in paths.as_array().ok_or("invalid_paths")? {
                let name = v.as_str().ok_or("invalid_path")?;
                if name
                    .split('/')
                    .any(|p| matches!(p, "" | "." | ".." | ".git"))
                {
                    return Err("unsafe_path".into());
                }
                let path = root.join(name);
                let mut parent = root.clone();
                for piece in name.split('/') {
                    parent.push(piece);
                    if parent.is_symlink() {
                        return Err("unsafe_path".into());
                    }
                }
                let value = match path.symlink_metadata() {
                    Ok(m) => Value::String(fingerprint(&path, &m, &mut buffer)?),
                    Err(e) if e.kind() == io::ErrorKind::NotFound => Value::Null,
                    _ => return Err("stat_failed".into()),
                };
                files.insert(name.into(), value);
            }
        }
        if digest(&Value::Object(files)) != s[key] || proof[key] != s[key] {
            return Ok(false);
        }
    }
    Ok(true)
}

fn checkout(root: &Path, cache: Option<&Cache>, previous: &Value) -> Result<Value> {
    let head = git(root, &["rev-parse", "HEAD", "--symbolic-full-name", "HEAD"])?;
    let (head, reference) = head.split_once('\n').ok_or("git_rev-parse_failed")?;
    let branch = reference.strip_prefix("refs/heads/").unwrap_or("");
    let rows = git(
        root,
        &["ls-files", "-t", "-s", "-o", "-z", "--exclude-standard"],
    )?;
    let mut index = String::new();
    let mut entries = BTreeMap::new();
    for row in rows.split_terminator('\0') {
        if let Some(name) = row.strip_prefix("? ") {
            entries.entry(name).or_insert(None);
        } else {
            let item = row.get(2..).ok_or("invalid_index")?;
            index.push_str(item);
            index.push('\0');
            let (meta, name) = item.split_once('\t').ok_or("invalid_index")?;
            let tracked = meta.starts_with("100") && meta.ends_with(" 0");
            entries.insert(name, tracked.then_some(meta));
        }
    }
    let mut files = Map::new();
    let mut buf = vec![0; 131072];
    let mut parents = HashSet::new();
    for (name, stage) in entries {
        let rel = Path::new(name);
        if [".agents/deliver", ".agents/worktrees", ".claude/worktrees"]
            .iter()
            .any(|d| rel.starts_with(d))
        {
            continue;
        }
        if rel.is_absolute() || name.split('/').any(|p| matches!(p, "" | "." | "..")) {
            return Err("unsafe_path".into());
        }
        let path = root.join(rel);
        let parent = path.parent().ok_or("unsafe_path")?;
        if !parents.contains(parent) {
            match parent.canonicalize() {
                Ok(p) if p == parent => {
                    parents.insert(p);
                }
                Err(e) if e.kind() == io::ErrorKind::NotFound => continue,
                _ => return Err(format!("symlink_parent:{name}")),
            }
        }
        let m = match path.symlink_metadata() {
            Ok(m) => m,
            Err(e) if e.kind() == io::ErrorKind::NotFound => continue,
            Err(_) => return Err("stat_failed".into()),
        };
        if let (Some(cache), Some(record), Some(old)) = (cache, stage, previous[name].as_str()) {
            if m.is_file() && cache.matches(&path, record, &m, old) {
                files.insert(name.into(), Value::String(old.into()));
                continue;
            }
        }
        files.insert(
            name.into(),
            Value::String(fingerprint(&path, &m, &mut buf)?),
        );
    }
    let mut result = json!({"head":head,"branch":branch,"index":digest(&Value::String(index))});
    result["files"] = Value::Object(files);
    Ok(result)
}

pub fn main_changed(s: &Value) -> Result<bool> {
    let root = Path::new(crate::state::field(s, "main")?);
    Ok(checkout(root, None, &Value::Null)? != s["main_before"])
}

pub fn snapshot(state: Option<&Value>) -> Result<Value> {
    let cache = state.and_then(Cache::load);
    let agent = if let Some(s) = state {
        let main = checkout(
            Path::new(crate::state::field(s, "main")?),
            cache.as_ref(),
            &s["main_before"]["files"],
        )?;
        if main != s["main_before"] {
            if interactive(s) {
                return Err("main_confirmation_required".into());
            }
            let old = s["main_before"]["files"]
                .as_object()
                .ok_or("invalid_state")?;
            let new = main["files"].as_object().ok_or("invalid_state")?;
            let mut changed: Vec<_> = old
                .keys()
                .chain(new.keys())
                .filter(|k| old.get(*k) != new.get(*k))
                .map(String::as_str)
                .collect();
            changed.sort_unstable();
            changed.dedup();
            if changed.is_empty() {
                changed.push("HEAD/index");
            }
            return Err(format!("main_checkout_changed:{}", changed.join(",")));
        }
        checkout(&cwd()?, cache.as_ref(), &s["before"]["files"])?
    } else {
        let root = cwd()?;
        if Path::new(&git(&root, &["rev-parse", "--show-toplevel"])?) != root {
            return Err("run_from_worktree_root".into());
        }
        checkout(&root, None, &Value::Null)?
    };
    Ok(
        json!({"snapshot":digest(&agent["files"]),"count":agent["files"].as_object().unwrap().len()}),
    )
}

pub fn interactive(s: &Value) -> bool {
    s["mode"] == "enforce"
        && s["config"]["main_checkout"] == "interactive"
        && s["step"] != "done"
        && s["step"] != "aborted"
        && (s["step"] != "ci" || s["ci_status"] == "failed")
        && s["publication"]["intent"].is_null()
}
