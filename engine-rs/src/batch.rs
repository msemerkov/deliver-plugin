//! Scan linked worktrees in Git order. Never wait for an active publisher.
use crate::{alerts, gate, reconcile, reconcile::Mode, state, workspace, Result};
use serde_json::{json, Value};
use std::{
    env,
    os::fd::AsRawFd,
    path::{Path, PathBuf},
};

fn common() -> Result<PathBuf> {
    Path::new(&gate::git(&["rev-parse", "--git-common-dir"])?)
        .canonicalize()
        .map_err(|_| "invalid_worktree".into())
}

fn visit(root: &Path, repo: &Path, mode: Mode, reason: &mut &'static str) -> Result<Option<Value>> {
    let path = root.join(".agents/deliver/state.json");
    // Check dangling links as well as existing ones, even for an absent state file.
    if path.ancestors().any(Path::is_symlink) {
        return Err("unsafe_state_path".into());
    }
    if !path.is_file() {
        return Ok(None);
    }
    env::set_current_dir(root).map_err(|_| "invalid_worktree")?;
    if common()? != repo {
        return Err("wrong_repository".into());
    }
    *reason = "invalid_state";
    let header: Value =
        serde_json::from_slice(&workspace::read_regular(&path).map_err(|_| "invalid_state")?)
            .map_err(|_| "invalid_state")?;
    if !header.is_object() {
        return Err("invalid_state".into());
    }
    if header["version"] == 1 {
        return Ok(None);
    }
    *reason = "missing_or_unsafe_lock";
    let lock =
        workspace::regular(Path::new(".agents/deliver/engine.lock")).map_err(|_| "missing_lock")?;
    *reason = "busy";
    // SAFETY: this live file owns the fd until synchronization and projection finish.
    if unsafe { libc::flock(lock.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } != 0 {
        return Err("busy".into());
    }
    *reason = "invalid_state";
    let s = state::load(false)?;
    if !reconcile::eligible(&s)? {
        return Ok(None);
    }
    *reason = "reconciliation_failed";
    let notice = (mode == Mode::Probe).then(|| alerts::notice_fields(&s));
    let mut result = reconcile::sync(s, mode, &mut None)?;
    if let Some(fields) = notice.filter(|_| result["discrepancy"] == true) {
        result["emitted"] = json!(alerts::emit(&fields, "drift"));
    }
    result["worktree"] = json!(root);
    Ok(Some(result))
}

pub fn run(shadow: bool, dry: bool) -> Result<Value> {
    if shadow {
        return Err("shadow_reconciliation_forbidden".into());
    }
    scan(Mode::from_dry_run(dry))
}

pub fn scan(mode: Mode) -> Result<Value> {
    let start = env::current_dir().map_err(|_| "workspace_unavailable")?;
    let repo = common()?;
    let mut flows = vec![];
    let mut errors = vec![];
    let list = gate::git(&["worktree", "list", "--porcelain", "-z"])?;
    for root in list
        .split('\0')
        .filter_map(|line| line.strip_prefix("worktree "))
        .skip(1)
    {
        let mut reason = "invalid_worktree";
        let result = visit(Path::new(root), &repo, mode, &mut reason);
        env::set_current_dir(&start).map_err(|_| "workspace_unavailable")?;
        match result {
            Ok(Some(v)) => flows.push(v),
            Ok(None) => (),
            Err(_) => errors.push(json!({"worktree":root,"reason":reason})),
        }
    }
    Ok(json!({"dry_run":mode != Mode::Apply,"flows":flows,"errors":errors}))
}
