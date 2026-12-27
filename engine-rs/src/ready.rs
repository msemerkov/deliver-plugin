//! Native-only queue. The coordinator lock serializes grant changes and assignments.
//! Flow files are private siblings of the queue, never a checkout's interactive state.
pub mod flow;
mod issues;
mod policy;
use crate::{canonical::digest, gate, profile, state::field, storage, workspace, Result};
use serde_json::{json, Value};
use std::{
    fs::{self, File},
    os::unix::fs::{DirBuilderExt, MetadataExt},
    path::{Path, PathBuf},
    sync::OnceLock,
};

static SESSION: OnceLock<Session> = OnceLock::new();
struct Session {
    path: PathBuf,
    grant: Value,
    claim: Value,
}
pub fn state_path() -> &'static Path {
    SESSION
        .get()
        .map_or(Path::new(".agents/deliver/state.json"), |ctx| {
            ctx.path.as_path()
        })
}
pub fn repository() -> Option<&'static str> {
    SESSION.get()?.grant["policy"]["repository"].as_str()
}

pub fn recheck_ci(s: &Value) -> Result<()> {
    let ctx = SESSION.get().ok_or("claim_context_required")?;
    drop(write_lock()?);
    if crate::publish::remote(field(s, "branch")?)? != s["pushed_sha"] {
        return Err("unexpected_remote_head".into());
    }
    flow::verify(&ctx.grant, &ctx.claim)
}
pub fn recheck(s: &Value) -> Result<()> {
    if s.get("claim").is_none() {
        return Ok(());
    }
    let ctx = SESSION.get().ok_or("claim_context_required")?;
    if s["claim"] != flow::binding(&ctx.claim) {
        return Err("wrong_assignment".into());
    }
    flow::verify(&ctx.grant, &ctx.claim)?;
    flow::publication(s)
}

fn identifier(s: &str) -> bool {
    (1..=128).contains(&s.len())
        && s.as_bytes()[0].is_ascii_alphanumeric()
        && s.bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"_.-".contains(&c))
}

// Serialize a single authoritative write with grant rotation. The queue
// lock must stay alive until the state rename or external command completes.
pub fn write_lock() -> Result<Option<File>> {
    let Some(ctx) = SESSION.get() else {
        return Ok(None);
    };
    let q = Queue::open()?;
    let id = field(&ctx.claim, "claim_id")?;
    if q.file(id) != ctx.path
        || q.data["grant"] != ctx.grant
        || q.assignment(id)?["status"] != "claimed"
        || gate::origin_hash()? != ctx.grant["origin_hash"]
    {
        return Err("revoked_claim".into());
    }
    policy::fresh(&ctx.grant["policy"])?;
    Ok(Some(q._lock))
}

struct Queue {
    dir: PathBuf,
    repo: String,
    main: PathBuf,
    data: Value,
    _lock: File,
}

// An old branch alone cannot tell us whether a PR was created or merged.
// Only a confirmed closed, unmerged request or a proven absence of writes
// makes a new assignment safe.
fn reconciled(repo: &str, old: &Value) -> Result<bool> {
    let branch = field(old, "branch")?;
    let remote = crate::publish::remote(branch)?;
    let publication = &old["publication"];
    let local = gate::git(&[
        "for-each-ref",
        "--format=%(objectname)",
        &format!("refs/heads/{branch}"),
    ])?;
    if publication.is_null() && old["pr_url"].is_null() {
        return Ok(remote.is_empty() && (local.is_empty() || old["base_sha"] == local));
    }
    if !local.is_empty() && local != publication["commit"] {
        return Ok(false);
    }
    if !remote.is_empty() && remote != publication["commit"] {
        return Ok(false);
    }
    if publication["intent"] == "commit" || publication["intent"] == "push" && remote.is_empty() {
        return Ok(false);
    }
    let prs = crate::ci::read(&[
        "gh",
        "pr",
        "list",
        "--repo",
        repo,
        "--head",
        branch,
        "--state",
        "all",
        "--json",
        "url,headRefOid,state,isCrossRepository",
    ])?;
    Ok(
        match prs.as_array().ok_or("invalid_pr_history")?.as_slice() {
            [] => old["pr_url"].is_null() && publication["intent"].is_null(),
            [pr] => {
                pr["state"] == "CLOSED"
                    && pr["isCrossRepository"] == false
                    && pr["headRefOid"] == publication["commit"]
                    && (old["pr_url"].is_null() || old["pr_url"] == pr["url"])
            }
            _ => false,
        },
    )
}

fn private_dir(common: &Path, repo: &str, main: &Path) -> Result<PathBuf> {
    let m = common.metadata().map_err(|_| "invalid_repository")?;
    let key = digest(&json!([common, m.dev(), m.ino(), repo]));
    let mut path = std::env::home_dir()
        .and_then(|p| p.canonicalize().ok())
        .ok_or("missing_home")?;
    for part in [".config", "deliver", "ready", &key] {
        path.push(part);
        if path.starts_with(main) || path.is_symlink() {
            return Err("unsafe_grant_directory".into());
        }
        if !path.exists() {
            match fs::DirBuilder::new().mode(0o700).create(&path) {
                Err(e) if e.kind() != std::io::ErrorKind::AlreadyExists => {
                    return Err("grant_directory_failed".into())
                }
                _ => (),
            }
        }
        let m = path
            .symlink_metadata()
            .map_err(|_| "unsafe_grant_directory")?;
        // SAFETY: geteuid has no preconditions.
        if !m.is_dir() || m.uid() != unsafe { libc::geteuid() } || m.mode() & 0o022 != 0 {
            return Err("unsafe_grant_directory".into());
        }
    }
    Ok(path)
}

impl Queue {
    fn open() -> Result<Self> {
        let repo = policy::origin()?;
        let common = PathBuf::from(gate::git(&["rev-parse", "--git-common-dir"])?)
            .canonicalize()
            .map_err(|_| "invalid_repository")?;
        let trees = gate::git(&["worktree", "list", "--porcelain", "-z"])?;
        let main = PathBuf::from(
            trees
                .split('\0')
                .next()
                .and_then(|s| s.strip_prefix("worktree "))
                .ok_or("missing_main")?,
        )
        .canonicalize()
        .map_err(|_| "missing_main")?;
        let dir = private_dir(&common, &repo, &main)?;
        let lock = storage::lock_path(&dir.join("queue.lock"))?;
        let data = match workspace::read_regular(&dir.join("queue.json")) {
            Ok(bytes) => serde_json::from_slice(&bytes).map_err(|_| "invalid_queue")?,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                json!({"claims":{},"audit":[],"grant":null})
            }
            Err(_) => return Err("invalid_queue".into()),
        };
        Ok(Self {
            repo,
            main,
            dir,
            data,
            _lock: lock,
        })
    }
    fn save(&self) -> Result<()> {
        storage::atomic(&self.dir.join("queue.json"), &self.data)
    }
    fn file(&self, id: &str) -> PathBuf {
        self.dir.join(format!("flow-{id}.json"))
    }
    fn assignment(&self, id: &str) -> Result<&Value> {
        self.data["claims"].get(id).ok_or("unknown_claim".into())
    }
    fn refresh(&mut self) -> Result<()> {
        let ids: Vec<_> = self.data["claims"]
            .as_object()
            .ok_or("invalid_queue")?
            .keys()
            .cloned()
            .collect();
        for id in ids {
            let path = self.file(&id);
            let a = &mut self.data["claims"][&id];
            if a["status"] != "claimed" || !path.try_exists().map_err(|_| "flow_unavailable")? {
                continue;
            }
            let bytes = workspace::read_regular(&path).map_err(|_| "flow_unavailable")?;
            let mut s: Value = serde_json::from_slice(&bytes).map_err(|_| "invalid_flow")?;
            crate::state::verify(&mut s)?;
            if s["claim"] != flow::binding(a) {
                return Err("wrong_assignment".into());
            }
            for k in [
                "flow_id",
                "revision",
                "step",
                "snapshot",
                "spec_hash",
                "contract_hash",
                "pushed_sha",
                "ci_status",
                "publication",
            ] {
                if let Some(v) = s.get(k) {
                    a[k] = v.clone()
                }
            }
            if let Some(pr) = s["mr_id"]
                .as_str()
                .or_else(|| s["publication"]["mr_id"].as_str())
            {
                a["pr_url"] = json!(format!("https://github.com/{}/pull/{pr}", self.repo))
            }
            if s["step"] == "done" && s["ci_status"] == "success" && s["pr_status"] == "open" {
                a["status"] = json!("pr-ready");
            } else if matches!(s["step"].as_str(), Some("blocked" | "aborted" | "done"))
                || (s["step"] == "ci"
                    && !matches!(s["ci_status"].as_str(), None | Some("pending" | "running")))
            {
                let reason = if s["ci_status"] == "skipped" {
                    "required_check_skipped"
                } else {
                    s["reason"].as_str().unwrap_or("ci_intervention")
                };
                self.block(&id, reason)?;
            }
        }
        Ok(())
    }
    fn block(&mut self, id: &str, reason: &str) -> Result<Value> {
        let a = self.assignment(id)?;
        if a["status"] != "claimed" {
            return Ok(a.clone());
        }
        let n = a["number"].as_u64().ok_or("invalid_claim")?;
        let grant = &self.data["grant"];
        let authorized = grant["generation"] == a["generation"]
            && policy::fresh(&grant["policy"]).is_ok()
            && gate::origin_hash().is_ok_and(|hash| hash == grant["origin_hash"])
            && policy::binary().is_ok_and(|(path, hash)| {
                grant["engine"] == json!(path) && grant["binary_digest"] == hash
            });
        let a = &mut self.data["claims"][id];
        a["status"] = json!("needs-human");
        a["blocked_at"] = json!(crate::projection::now());
        a["reason"] = json!(reason);
        a["sync"] = json!(if authorized {
            "pending"
        } else {
            "unauthorized"
        });
        self.save()?;
        if authorized {
            self.data["claims"][id]["sync"] = json!(if issues::label(&self.repo, n).is_ok() {
                "confirmed"
            } else {
                "failed_or_uncertain"
            });
            self.save()?;
        }
        Ok(self.assignment(id)?.clone())
    }
    fn claim(&mut self) -> Result<Value> {
        let grant = &self.data["grant"];
        policy::live(grant, &self.repo)?;
        let p = &grant["policy"];
        let claims = self.data["claims"].as_object().ok_or("invalid_queue")?;
        if (claims.values().filter(|a| a["status"] == "claimed").count() as u64)
            >= p["max_parallel_tasks"].as_u64().unwrap()
        {
            return Ok(json!({"status":"busy"}));
        }
        let mut diagnostics = vec![];
        for n in issues::list(&self.repo)? {
            let prior: Vec<_> = claims.values().filter(|a| a["number"] == n).collect();
            if prior.iter().any(|a| a["status"] != "needs-human") {
                continue;
            }
            let mut a = match issues::eligible(p, n) {
                Ok(v) => v,
                Err(e) => {
                    diagnostics.push(json!({"number":n,"reason":e}));
                    continue;
                }
            };
            let mut reconciled = true;
            for old in prior {
                if issues::stamp(&a["ready_at"])? <= issues::stamp(&old["blocked_at"])?
                    || !self::reconciled(&self.repo, old).unwrap_or(false)
                {
                    reconciled = false;
                    break;
                }
            }
            if !reconciled {
                diagnostics.push(json!({"number":n,"reason":"rearm_or_reconciliation_required"}));
                continue;
            }
            let id = storage::uuid4()?;
            let branch = format!("deliver-ready/{id}");
            let wt = self
                .main
                .join(".agents/worktrees")
                .join(branch.replace('/', "+"));
            if self.main.join(".agents").is_symlink()
                || wt.parent().unwrap().is_symlink()
                || wt.exists()
                || wt.is_symlink()
            {
                return Err("unsafe_worktree".into());
            }
            a["claim_id"] = json!(id);
            a["branch"] = json!(branch);
            a["worktree"] = json!(wt);
            a["status"] = json!("claimed");
            a["generation"] = grant["generation"].clone();
            a["policy_digest"] = grant["digest"].clone();
            a["base_sha"] = grant["base_sha"].clone();
            policy::fresh(p)?;
            self.data["claims"][&id] = a.clone();
            self.save()?;
            a["diagnostics"] = json!(diagnostics);
            return Ok(a);
        }
        Ok(json!({"status":"empty","diagnostics":diagnostics}))
    }
    fn rotate(&mut self, grant: Value) -> Result<Value> {
        for a in self.data["claims"]
            .as_object_mut()
            .ok_or("invalid_queue")?
            .values_mut()
            .filter(|a| a["status"] == "claimed")
        {
            a["status"] = json!("needs-human");
            a["reason"] = json!("grant_revoked");
            a["blocked_at"] = json!(crate::projection::now());
            a["sync"] = json!("unauthorized");
        }
        self.data["grant"] = grant;
        self.save()?;
        Ok(json!({"status":if self.data["grant"].is_null(){"revoked"}else{"authorized"}}))
    }
}

// Probe only a generated worktree name. This must not create a queue or
// require a GitHub origin for ordinary interactive worktrees.
fn recorded(here: &Path, id: &str) -> Result<bool> {
    if id.len() != 32
        || !id.bytes().all(|b| b.is_ascii_hexdigit())
        || !here
            .parent()
            .is_some_and(|p| p.ends_with(".agents/worktrees"))
    {
        return Ok(false);
    }
    let home = std::env::home_dir()
        .and_then(|p| p.canonicalize().ok())
        .ok_or("missing_home")?;
    let root = home.join(".config/deliver/ready");
    let entries = match root.read_dir() {
        Ok(rows) => rows,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(false),
        Err(_) => return Err("queue_unavailable".into()),
    };
    for entry in entries {
        let path = entry.map_err(|_| "queue_unavailable")?.path();
        if !path
            .file_name()
            .and_then(|n| n.to_str())
            .is_some_and(|n| n.len() == 64 && n.bytes().all(|b| b.is_ascii_hexdigit()))
        {
            continue;
        }
        let bytes = match workspace::read_pinned(&path.join("queue.json")) {
            Ok(bytes) => bytes,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => continue,
            Err(_) => return Err("queue_unavailable".into()),
        };
        let queue: Value = serde_json::from_slice(&bytes).map_err(|_| "invalid_queue")?;
        if let Some(a) = queue["claims"].get(id) {
            if a["worktree"] != json!(here) {
                return Err("wrong_assignment".into());
            }
            return Ok(true);
        }
    }
    Ok(false)
}

pub fn dispatch(
    args: &[&str],
    shadow: bool,
    compact: bool,
    note: &mut Option<Value>,
    normal: impl FnOnce(&mut Option<Value>) -> Result<Value>,
) -> Result<Value> {
    let here = std::env::current_dir().map_err(|_| "missing_workspace")?;
    let reserved = here
        .file_name()
        .and_then(|s| s.to_str())
        .and_then(|s| s.strip_prefix("deliver-ready+"));
    if !matches!(args, ["ready", ..] | ["init", "--claim", ..]) {
        let Some(id) = reserved else {
            return normal(note);
        };
        if !recorded(&here, id)? {
            return normal(note);
        }
    }
    if shadow || cfg!(feature = "legacy-compat") {
        return Err("native_enforce_required".into());
    }
    if args == ["ready", "--help"] {
        return Ok(
            json!({"ready":["authorize --policy FILE","revoke","claim","status","resume --claim ID","block --claim ID --reason CODE","decide --flow FLOW --rev REV --id REQUEST"]}),
        );
    }
    let mut q = Queue::open()?;
    q.refresh()?;
    q.save()?;
    match args {
        ["ready", "authorize", "--policy", file] => q.rotate(policy::authorize(file, &q.repo)?),
        ["ready", "revoke"] => q.rotate(Value::Null),
        ["ready", "claim"] => q.claim(),
        ["ready", "status"] => Ok(json!({"claims":q.data["claims"],"audit":q.data["audit"]})),
        ["ready", "resume", "--claim", id] => Ok(q.assignment(id)?.clone()),
        ["ready", "block", "--claim", id, "--reason", code] if identifier(code) => {
            q.block(id, code)
        }
        _ => q.execute(
            reserved.ok_or("claimed_worktree_required")?,
            args,
            compact,
            note,
            normal,
        ),
    }
}
