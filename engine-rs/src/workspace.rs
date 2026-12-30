use crate::{canonical::digest, Result};
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::collections::HashSet;
use std::fmt::Write as _;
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

fn worktree_diff(args: &[&str]) -> bool {
    args.first() == Some(&"diff")
        && !args
            .iter()
            .take_while(|arg| **arg != "--")
            .any(|arg| *arg == "--cached")
}

#[test]
fn cached_path_is_not_an_index_option() {
    assert!(worktree_diff(&["diff", "--name-only", "--", "--cached"]));
    assert!(!worktree_diff(&["diff", "--cached", "--", "--cached"]));
}

fn git_command(root: &Path, args: &[&str]) -> Command {
    let mut cmd = Command::new("git");
    // Never inherit a Git trace destination, worktree override or alternate index.
    for key in std::env::vars_os().map(|(key, _)| key) {
        if key.as_encoded_bytes().starts_with(b"GIT_") {
            cmd.env_remove(key);
        }
    }
    cmd.current_dir(root)
        .args(["--no-optional-locks", "-c", "core.fsmonitor=false"]);
    if worktree_diff(args) {
        cmd.args(["-c", "diff.autoRefreshIndex=true"]);
    }
    cmd.args(args)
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
        .stderr(Stdio::null());
    cmd
}

pub fn git(root: &Path, args: &[&str]) -> Result<String> {
    let mut cmd = git_command(root, args);
    // With stale stat entries, Git diff may rewrite the index even with
    // --no-optional-locks. Disabling auto-refresh reports unchanged files
    // as modified, so let Git refresh a private copy for worktree diffs.
    let _index = if worktree_diff(args) {
        let copy = diff_index(root)?;
        cmd.env("GIT_INDEX_FILE", copy.0.join("index"));
        Some(copy)
    } else {
        None
    };
    git_reply(args[0], cmd.output())
}

fn git_reply(name: &str, output: io::Result<std::process::Output>) -> Result<String> {
    let error = || format!("git_{name}_failed");
    let p = output.map_err(|_| error())?;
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

// Only the read-only lookup overlaps the progress commit. Always reap
// the probe and never return a metrics destination on a failed commit.
pub fn common_dir_after(progress: impl FnOnce() -> Result<()>) -> Result<PathBuf> {
    let args = ["rev-parse", "--git-common-dir"];
    let root = Path::new(".");
    let probe = git_command(root, &args).stdout(Stdio::piped()).spawn();
    let committed = progress();
    let path = match probe {
        Ok(child) => git_reply(args[0], child.wait_with_output()),
        Err(e) if launch_limit(&e) => {
            committed?;
            return git(root, &args).map(PathBuf::from);
        }
        Err(_) => Err("git_rev-parse_failed".into()),
    };
    committed?;
    path.map(PathBuf::from)
}

#[test]
fn failed_progress_prevents_metrics_destination() {
    assert_eq!(
        common_dir_after(|| Err("progress_failed".into())).unwrap_err(),
        "progress_failed"
    );
}

fn launch_limit(e: &io::Error) -> bool {
    matches!(
        e.raw_os_error(),
        Some(libc::EAGAIN | libc::EMFILE | libc::ENFILE)
    )
}

// A second child may exceed the PID or pipe limit. Retry only a failed
// launch of this read-only probe, once the first child has been reaped.
fn worktrees_after(
    listing: io::Result<std::process::Child>,
    sequential: impl FnOnce() -> Result<String>,
) -> Result<String> {
    match listing {
        Ok(child) => git_reply("worktree", child.wait_with_output()),
        Err(e) if launch_limit(&e) => sequential(),
        Err(_) => Err("git_worktree_failed".into()),
    }
}

pub fn identity() -> Result<Value> {
    let here = cwd()?;
    // Overlap two independent read-only probes. The first returns just the
    // checkout path and branch. Always reap both before reporting an error.
    let top = git_command(
        &here,
        &["rev-parse", "--show-toplevel", "--abbrev-ref", "HEAD"],
    )
    .stdout(Stdio::piped())
    .spawn()
    .map_err(|_| "git_rev-parse_failed")?;
    let list = ["worktree", "list", "--porcelain", "-z"];
    let listing = git_command(&here, &list).stdout(Stdio::piped()).spawn();
    let output = git_reply("rev-parse", top.wait_with_output());
    let trees = worktrees_after(listing, || git(&here, &list));
    let output = output?;
    let (top, branch) = output.rsplit_once('\n').ok_or("git_rev-parse_failed")?;
    if Path::new(top) != here {
        return Err("run_from_worktree_root".into());
    }
    let trees = trees?;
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
    // Seatbelt may allow the snapshot but deny reading /private and /private/tmp.
    // Ask the kernel to reject symlinks in every component in one open.
    #[cfg(target_os = "macos")]
    if folder.is_absolute() {
        return OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_DIRECTORY | libc::O_NOFOLLOW_ANY)
            .open(folder);
    }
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

    fn matches(
        &self,
        path: &Path,
        record: &str,
        m: &Metadata,
        old: &str,
        scratch: &mut String,
    ) -> bool {
        let ct = ns(m.ctime(), m.ctime_nsec());

        if self.stamp.dev() != m.dev()
            || m.ctime_nsec() == 0
            || ct >= ns(self.stamp.mtime(), self.stamp.mtime_nsec())
        {
            return false;
        }
        let key = cache_key(path, record, m, old, scratch);
        self.keys.contains(&key)
    }
}

fn cache_key(path: &Path, record: &str, m: &Metadata, old: &str, scratch: &mut String) -> [u8; 32] {
    let ct = ns(m.ctime(), m.ctime_nsec());
    let mt = ns(m.mtime(), m.mtime_nsec());
    scratch.clear();
    write!(
        scratch,
        "{}\0{record}\0{}:{}:{}:{}:{ct}:{mt}:{old}",
        path.display(),
        m.dev(),
        m.ino(),
        m.mode(),
        m.size()
    )
    .unwrap();
    Sha256::digest(scratch.as_bytes()).into()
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
    let mut result = String::with_capacity(68);
    write!(result, "{}:{:x}", m.mode() & 0o777, hash.finalize()).unwrap();
    Ok(result)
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
    inspect_tree(s)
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

type Entry<'a> = (&'a str, Option<&'a str>);

fn cacheable_stage(record: Option<&str>) -> Option<&str> {
    record.filter(|meta| meta.starts_with("100") && meta.ends_with(" 0"))
}

fn index_entries(rows: &str) -> Result<(String, Vec<Entry<'_>>)> {
    let mut index = String::with_capacity(rows.len());
    let mut entries = Vec::new();
    for row in rows.split_terminator('\0') {
        if let Some(name) = row.strip_prefix("? ") {
            entries.push((name, None));
        } else {
            let item = row.get(2..).ok_or("invalid_index")?;
            index.push_str(item);
            index.push('\0');
            let (meta, name) = item.split_once('\t').ok_or("invalid_index")?;
            entries.push((name, Some(meta)));
        }
    }
    // Keep all stages in the index digest, but scan each path only once.
    // A tracked record wins over an untracked one, and the last stage wins.
    entries.sort_by_key(|e| e.0);
    entries.dedup_by(|later, first| {
        if later.0 != first.0 {
            return false;
        }
        if later.1.is_some() {
            first.1 = later.1;
        }
        true
    });
    Ok((index, entries))
}

fn scan(
    root: &Path,
    cache: Option<&Cache>,
    previous: &Value,
    capture: Option<&mut Vec<u8>>,
) -> Result<Value> {
    let head = git(root, &["rev-parse", "HEAD", "--symbolic-full-name", "HEAD"])?;
    let (head, reference) = head.split_once('\n').ok_or("git_rev-parse_failed")?;
    let branch = reference.strip_prefix("refs/heads/").unwrap_or("");
    let rows = git(
        root,
        &["ls-files", "-t", "-s", "-o", "-z", "--exclude-standard"],
    )?;
    let (index, entries) = index_entries(&rows)?;
    let files = scan_files(root, entries, cache, previous, capture)?;
    let mut result = json!({"head":head,"branch":branch,"index":digest(&Value::String(index))});
    result["files"] = files;
    Ok(result)
}

// A standalone snapshot needs the file map only. Verify HEAD and the root
// together and avoid formatting, copying and hashing unused index records.
fn plain_files(root: &Path) -> Result<Value> {
    let identity = git(root, &["rev-parse", "--show-toplevel", "--verify", "HEAD"])?;
    let (top, _) = identity.rsplit_once('\n').ok_or("git_rev-parse_failed")?;
    if Path::new(top) != root {
        return Err("run_from_worktree_root".into());
    }
    let rows = git(root, &["ls-files", "-c", "-o", "-z", "--exclude-standard"])?;
    let mut entries: Vec<Entry<'_>> = rows
        .split_terminator('\0')
        .map(|name| (name, None))
        .collect();
    entries.sort_unstable_by_key(|e| e.0);
    entries.dedup();
    scan_files(root, entries, None, &Value::Null, None)
}

fn scan_files(
    root: &Path,
    entries: Vec<Entry<'_>>,
    cache: Option<&Cache>,
    previous: &Value,
    mut capture: Option<&mut Vec<u8>>,
) -> Result<Value> {
    let mut files = Vec::with_capacity(entries.len());
    let mut buf = vec![0; 131072];
    let mut parents = HashSet::new();
    let mut scratch = String::new();
    let mut path = PathBuf::new();
    for (name, stage) in entries {
        let stage = cacheable_stage(stage);
        let rel = Path::new(name);
        if name.starts_with('.') && EXCLUDE.iter().any(|d| rel.starts_with(d)) {
            continue;
        }
        if rel.is_absolute() || name.split('/').any(|p| matches!(p, "" | "." | "..")) {
            return Err("unsafe_path".into());
        }
        path.clear();
        path.push(root);
        path.push(rel);
        let directory = name.rsplit_once('/').map_or("", |p| p.0);
        if !parents.contains(directory) {
            let parent = path.parent().ok_or("unsafe_path")?;
            match parent.canonicalize() {
                Ok(p) if p == parent => {
                    parents.insert(directory);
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
            if m.is_file() && cache.matches(&path, record, &m, old, &mut scratch) {
                files.push((name.into(), Value::String(old.into())));
                continue;
            }
        }
        let hash = fingerprint(&path, &m, &mut buf)?;
        if let (Some(keys), Some(record)) = (capture.as_mut(), stage) {
            if m.is_file() {
                keys.extend(cache_key(&path, record, &m, &hash, &mut scratch));
            }
        }
        files.push((name.into(), Value::String(hash)));
    }
    Ok(Value::Object(files.into_iter().collect()))
}

pub fn main_changed(s: &Value) -> Result<bool> {
    let root = Path::new(crate::state::field(s, "main")?);
    Ok(checkout(root, None, &Value::Null)? != s["main_before"])
}

fn inspect_tree(s: &Value) -> Result<Value> {
    let cache = Cache::load(s);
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
    checkout(&cwd()?, cache.as_ref(), &s["before"]["files"])
}

pub fn snapshot(state: Option<&Value>) -> Result<Value> {
    let files = match state {
        Some(s) => inspect_tree(s)?["files"].take(),
        None => plain_files(&cwd()?)?,
    };
    Ok(json!({"snapshot":digest(&files),"count":files.as_object().unwrap().len()}))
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

#[test]
fn scan_sorts_paths_without_reordering_the_index_or_caching_unmerged_files() {
    // ls-files emits untracked paths before staged paths and multiple stages for conflicts.
    let rows = concat!(
        "? z\0? a\0",
        "H 100644 ac 0\tb\tname\0",
        "M 100644 01 1\ta\0M 100644 02 2\ta\0M 100644 03 3\ta\0",
        "H 100755 ff 0\tc\0? c\0? z\0"
    );
    let (index, entries) = index_entries(rows).unwrap();
    assert_eq!(
        index,
        concat!(
            "100644 ac 0\tb\tname\0",
            "100644 01 1\ta\0",
            "100644 02 2\ta\0",
            "100644 03 3\ta\0",
            "100755 ff 0\tc\0"
        )
    );
    assert_eq!(cacheable_stage(entries[0].1), None);
    assert_eq!(cacheable_stage(entries[1].1), Some("100644 ac 0"));
    for meta in ["100644 01 1", "100755 02 2", "120000 bb 0", "160000 cc 0"] {
        assert_eq!(cacheable_stage(Some(meta)), None);
    }
    assert_eq!(
        entries,
        vec![
            ("a", Some("100644 03 3")),
            ("b\tname", Some("100644 ac 0")),
            ("c", Some("100755 ff 0")),
            ("z", None),
        ]
    );
    assert!(index_entries("H missing_separator\0").is_err());
    assert_eq!(index_entries("").unwrap(), (String::new(), vec![]));
}

#[test]
fn reused_buffer_keeps_the_exact_v2_cache_key() {
    let path = std::env::current_exe().unwrap();
    let m = path.metadata().unwrap();
    let mut scratch = String::new();
    for (record, old) in [("100644 000000abc 0", "420:проба"), ("100755 a 0", "1:a")] {
        let expected = Sha256::digest(format!(
            "{}\0{record}\0{}:{}:{}:{}:{}:{}:{old}",
            path.display(),
            m.dev(),
            m.ino(),
            m.mode(),
            m.size(),
            ns(m.ctime(), m.ctime_nsec()),
            ns(m.mtime(), m.mtime_nsec())
        ));
        assert_eq!(
            cache_key(&path, record, &m, old, &mut scratch)[..],
            expected[..]
        );
    }
}

#[test]
fn retry_only_worktree_probe_launch_resource_errors() {
    for number in [libc::EAGAIN, libc::EMFILE, libc::ENFILE] {
        let listing = Err(io::Error::from_raw_os_error(number));
        assert_eq!(
            worktrees_after(listing, || Ok("retry".into())).unwrap(),
            "retry"
        );
    }
    let listing = Err(io::Error::from_raw_os_error(libc::EACCES));
    assert_eq!(
        worktrees_after(listing, || unreachable!()).unwrap_err(),
        "git_worktree_failed"
    );
}
