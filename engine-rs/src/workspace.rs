use crate::{canonical::digest, Result};
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, HashSet};
use std::fs::{self, File, Metadata, OpenOptions};
use std::io::{self, Read};
use std::os::fd::{AsRawFd, FromRawFd};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

struct DiffIndex(PathBuf);
impl Drop for DiffIndex {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn diff_index(root: &Path) -> Result<DiffIndex> {
    use std::os::unix::fs::DirBuilderExt;
    let path = git(
        root,
        &["rev-parse", "--path-format=absolute", "--git-path", "index"],
    )?;
    let dir = std::env::temp_dir()
        .canonicalize()
        .map_err(|_| "temp_unavailable")?
        .join(format!("deliver-index-{:032x}", crate::storage::nonce()?));
    fs::DirBuilder::new()
        .mode(0o700)
        .create(&dir)
        .map_err(|_| "temp_unavailable")?;
    let tmp = DiffIndex(dir);
    let mut source = regular(Path::new(&path)).map_err(|_| "git_index_unavailable")?;
    let modified = source
        .metadata()
        .and_then(|m| m.modified())
        .map_err(|_| "git_index_unavailable")?;
    let mut copy = File::create_new(tmp.0.join("index")).map_err(|_| "temp_unavailable")?;
    // Git uses the index timestamp to detect same-size edits in a racy checkout.
    io::copy(&mut source, &mut copy)
        .and_then(|_| copy.set_modified(modified))
        .map_err(|_| "temp_unavailable")?;
    Ok(tmp)
}

pub fn git(root: &Path, args: &[&str]) -> Result<String> {
    let error = || format!("git_{}_failed", args[0]);
    let mut cmd = Command::new("git");
    // Never inherit a Git trace destination, worktree override or alternate index.
    for key in std::env::vars_os().map(|(key, _)| key) {
        if key.as_encoded_bytes().starts_with(b"GIT_") {
            cmd.env_remove(key);
        }
    }
    // With stale stat entries, Git diff may rewrite the index even with
    // --no-optional-locks. Disabling auto-refresh reports unchanged files
    // as modified, so let Git refresh a private copy for worktree diffs.
    let _index = if args.first() == Some(&"diff") && !args.contains(&"--cached") {
        let copy = diff_index(root)?;
        cmd.env("GIT_INDEX_FILE", copy.0.join("index"))
            .args(["-c", "diff.autoRefreshIndex=true"]);
        Some(copy)
    } else {
        None
    };
    let p = cmd
        .current_dir(root)
        .args(["--no-optional-locks", "-c", "core.fsmonitor=false"])
        .args(args)
        // A local RED replay clone is the sole exception to the transport ban.
        .env(
            "GIT_ALLOW_PROTOCOL",
            if matches!(
                args,
                [
                    "clone",
                    "--quiet",
                    "--no-hardlinks",
                    "--no-checkout",
                    ".",
                    _
                ]
            ) {
                "file"
            } else {
                ""
            },
        )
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

// Keep each directory pinned while opening the next component. Neither
// a report read nor a prune operation should follow a swapped symlink.
fn open_child(dir: &File, name: &std::ffi::OsStr, flags: i32) -> io::Result<File> {
    let name = std::ffi::CString::new(name.as_encoded_bytes())?;
    // SAFETY: dir and the NUL-terminated name live through openat.
    let fd = unsafe {
        libc::openat(
            dir.as_raw_fd(),
            name.as_ptr(),
            libc::O_RDONLY | libc::O_NOFOLLOW | libc::O_CLOEXEC | flags,
        )
    };
    if fd < 0 {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: openat returned a new owned descriptor.
    Ok(unsafe { File::from_raw_fd(fd) })
}

pub fn pinned(folder: &Path) -> io::Result<File> {
    let mut parent = File::open(".")?;
    for part in folder {
        parent = open_child(&parent, part, libc::O_DIRECTORY)?;
    }
    Ok(parent)
}

pub fn regular_pinned(path: &Path) -> io::Result<File> {
    // macOS exposes temporary files via these standard system aliases.
    #[cfg(target_os = "macos")]
    let resolved = ["/tmp", "/var"].iter().find_map(|prefix| {
        path.strip_prefix(prefix)
            .ok()
            .map(|suffix| Path::new("/private").join(&prefix[1..]).join(suffix))
    });
    #[cfg(target_os = "macos")]
    let path = resolved.as_deref().unwrap_or(path);
    let parent = pinned(path.parent().ok_or(io::ErrorKind::InvalidInput)?)?;
    let file = open_child(
        &parent,
        path.file_name().ok_or(io::ErrorKind::InvalidInput)?,
        libc::O_NONBLOCK,
    )?;
    if !file.metadata()?.is_file() {
        return Err(io::ErrorKind::InvalidData.into());
    }
    Ok(file)
}

pub fn read_pinned(path: &Path) -> io::Result<Vec<u8>> {
    let mut raw = Vec::new();
    regular_pinned(path)?.read_to_end(&mut raw)?;
    Ok(raw)
}

pub fn regular(path: &Path) -> io::Result<File> {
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

        if self.stamp.dev() != m.dev()
            || m.ctime_nsec() == 0
            || ct >= ns(self.stamp.mtime(), self.stamp.mtime_nsec())
        {
            return false;
        }
        let key = cache_key(path, record, m, old);
        self.keys.contains(&key)
    }
}

fn cache_key(path: &Path, record: &str, m: &Metadata, old: &str) -> [u8; 32] {
    let ct = ns(m.ctime(), m.ctime_nsec());
    let mt = ns(m.mtime(), m.mtime_nsec());
    Sha256::digest(format!(
        "{}\0{record}\0{}:{}:{}:{}:{ct}:{mt}:{old}",
        path.display(),
        m.dev(),
        m.ino(),
        m.mode(),
        m.size()
    ))
    .into()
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
    let binding = evidence(s, &tree)?;
    Ok(["snapshot", "spec_hash", "contract_hash"]
        .iter()
        .all(|&k| binding[k] == s[k] && proof[k] == s[k]))
}

pub fn inspect(s: &Value) -> Result<Value> {
    if identity()?
        .as_object()
        .unwrap()
        .iter()
        .any(|(k, v)| s[k] != *v)
    {
        return Err("wrong_worktree_or_branch".into());
    }
    inspect_tree(Some(s))
}

pub fn safe_relative(name: &str) -> Result<PathBuf> {
    let mut path = PathBuf::new();
    for piece in name.split('/') {
        if matches!(piece, "" | "." | ".." | ".git") {
            return Err("unsafe_path".into());
        }
        path.push(piece);
        if path.is_symlink() {
            return Err(format!("symlink_path:{name}"));
        }
    }
    Ok(path)
}

pub fn evidence(s: &Value, tree: &Value) -> Result<Value> {
    let root = cwd()?;
    let mut binding = json!({"snapshot":digest(&tree["files"]),"base":s["diff_base"]});
    let mut buffer = vec![0; 131072];
    for (group, key) in [("specs", "spec_hash"), ("contracts", "contract_hash")] {
        let mut files = Map::new();
        if let Some(paths) = s["config"].get(group) {
            for v in paths.as_array().ok_or("invalid_paths")? {
                let name = v.as_str().ok_or("invalid_path")?;
                let path = root.join(safe_relative(name)?);
                let value = match path.symlink_metadata() {
                    Ok(m) => Value::String(fingerprint(&path, &m, &mut buffer)?),
                    Err(e) if e.kind() == io::ErrorKind::NotFound => Value::Null,
                    _ => return Err("stat_failed".into()),
                };
                files.insert(name.into(), value);
            }
        }
        binding[key] = json!(digest(&Value::Object(files)));
    }
    Ok(binding)
}

pub fn safe(name: &str) -> Option<PathBuf> {
    if name
        .split('/')
        .any(|p| matches!(p, "" | "." | ".." | ".git"))
    {
        return None;
    }
    let path = std::env::current_dir().ok()?.join(name);
    (path.canonicalize().ok()? == path).then_some(path)
}

fn checkout(root: &Path, cache: Option<&Cache>, previous: &Value) -> Result<Value> {
    scan(root, cache, previous, None)
}
pub const EXCLUDE: [&str; 3] = [".agents/deliver", ".agents/worktrees", ".claude/worktrees"];

pub fn initial(root: &Path, capture: Option<&mut Vec<u8>>) -> Result<Value> {
    scan(root, None, &Value::Null, capture)
}
fn scan(
    root: &Path,
    cache: Option<&Cache>,
    previous: &Value,
    mut capture: Option<&mut Vec<u8>>,
) -> Result<Value> {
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
        if EXCLUDE.iter().any(|d| rel.starts_with(d)) {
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
        let hash = fingerprint(&path, &m, &mut buf)?;
        if let (Some(keys), Some(record)) = (capture.as_mut(), stage) {
            if m.is_file() {
                keys.extend(cache_key(&path, record, &m, &hash));
            }
        }
        files.insert(name.into(), Value::String(hash));
    }
    let mut result = json!({"head":head,"branch":branch,"index":digest(&Value::String(index))});
    result["files"] = Value::Object(files);
    Ok(result)
}

pub fn main_changed(s: &Value) -> Result<bool> {
    let root = Path::new(crate::state::field(s, "main")?);
    Ok(checkout(root, None, &Value::Null)? != s["main_before"])
}

fn inspect_tree(state: Option<&Value>) -> Result<Value> {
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
    Ok(agent)
}

pub fn snapshot(state: Option<&Value>) -> Result<Value> {
    let agent = inspect_tree(state)?;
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

#[test]
fn diff_finds_same_size_edits_at_index_timestamp() {
    let dir = std::env::temp_dir().join(format!(
        "deliver-race-{:032x}",
        crate::storage::nonce().unwrap()
    ));
    fs::create_dir(&dir).unwrap();
    let tmp = DiffIndex(dir);
    let repo = &tmp.0;
    git(repo, &["init", "-q"]).unwrap();
    git(repo, &["config", "core.trustctime", "false"]).unwrap();
    git(repo, &["config", "core.checkStat", "minimal"]).unwrap();
    let time = std::time::UNIX_EPOCH + std::time::Duration::from_secs(123456789);
    let product = repo.join("product");
    let index = repo.join(".git/index");
    let stamp = |path: &Path| File::open(path).unwrap().set_modified(time).unwrap();
    fs::write(&product, "old").unwrap();
    stamp(&product);
    git(repo, &["add", "product"]).unwrap();
    stamp(&index);
    fs::write(&product, "new").unwrap();
    stamp(&product);
    assert_eq!(
        git(repo, &["diff", "--name-only", "--"]).unwrap(),
        "product"
    );
    assert_eq!(index.metadata().unwrap().modified().unwrap(), time);
}
