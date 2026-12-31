//! Native-only queue. The coordinator lock serializes grant changes and assignments.
//! Flow files are private siblings of the queue, never a checkout's interactive state.
mod base;
pub mod ci_retry;
pub mod flow;
mod issues;
mod policy;
mod recovery;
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
    SESSION
        .get()
        .and_then(|ctx| ctx.grant["policy"]["repository"].as_str())
        .or_else(|| recovery::STATUS_REPO.get().map(String::as_str))
}

pub fn recheck_ci(s: &Value) -> Result<()> {
    let ctx = SESSION.get().ok_or("claim_context_required")?;
    if s["claim"] != flow::binding(&ctx.claim)
        || s["branch"] != ctx.claim["branch"]
        || s["gates"]["gate_b"] != "approved"
        || s["publication"]["commit"] != s["pushed_sha"]
        || s["publication"]["mr_id"] != s["mr_id"]
        || !s["publication"]["intent"].is_null()
    {
        return Err("publication_changed".into());
    }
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
        || flow::binding(q.assignment(id)?) != flow::binding(&ctx.claim)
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
    // Rearm runs before SESSION exists, so GH_HOST is not yet pinned.
    let prs = crate::ci::read(&[
        "gh",
        "pr",
        "list",
        "--repo",
        &format!("github.com/{repo}"),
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
    fn read_flow(&self, a: &Value) -> Result<Option<Value>> {
        let path = self.file(field(a, "claim_id")?);
        let bytes = match workspace::read_regular(&path) {
            Ok(bytes) => bytes,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound && a["flow_id"].is_null() => {
                return Ok(None)
            }
            Err(_) => return Err("flow_unavailable".into()),
        };
        let mut s: Value = serde_json::from_slice(&bytes).map_err(|_| "invalid_flow")?;
        crate::state::verify(&mut s)?;
        if s["claim"] != flow::binding(a)
            || (!a["flow_id"].is_null() && s["flow_id"] != a["flow_id"])
            || s["revision"].as_u64() < a["revision"].as_u64()
        {
            return Err("wrong_assignment".into());
        }
        Ok(Some(s))
    }
    fn publication(repo: &str, a: &mut Value, s: &Value) {
        if let Some(v) = s.get("publication") {
            a["publication"] = v.clone();
        }
        if let Some(pr) = s["mr_id"]
            .as_str()
            .or_else(|| s["publication"]["mr_id"].as_str())
        {
            a["pr_url"] = json!(format!("https://github.com/{repo}/pull/{pr}"))
        }
    }
    // Revocation deliberately skips refresh. A crash can leave a request
    // intent in the authoritative flow while the queue still shows no writes.
    fn can_rearm(&self, old: &Value) -> Result<bool> {
        let mut latest = old.clone();
        if let Some(s) = self.read_flow(old)? {
            Self::publication(&self.repo, &mut latest, &s);
        }
        reconciled(&self.repo, &latest)
    }
    fn refresh(&mut self) -> Result<()> {
        let ids: Vec<_> = self.data["claims"]
            .as_object()
            .ok_or("invalid_queue")?
            .keys()
            .cloned()
            .collect();
        for id in ids {
            let a = self.assignment(&id)?;
            if a["status"] != "claimed" {
                continue;
            }
            let Some(s) = self.read_flow(a)? else {
                continue;
            };
            let a = &mut self.data["claims"][&id];
            Self::publication(&self.repo, a, &s);
            for k in [
                "flow_id",
                "revision",
                "step",
                "snapshot",
                "spec_hash",
                "contract_hash",
                "pushed_sha",
                "ci_status",
            ] {
                if let Some(v) = s.get(k) {
                    a[k] = v.clone()
                }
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
                if matches!(reason, "ci_intervention" | "required_check_skipped")
                    && s["step"] == "ci"
                    && matches!(
                        s["ci_status"].as_str(),
                        Some("failed" | "canceled" | "timeout" | "skipped")
                    )
                {
                    a["ci_block_revision"] = s["revision"].clone();
                }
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
            && grant["digest"] == a["policy_digest"]
            && policy::fresh(&grant["policy"]).is_ok()
            && gate::origin_hash().is_ok_and(|hash| hash == grant["origin_hash"])
            && self.live().is_ok();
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
            let recoverable = self.assignment(id)?.get("ci_block_revision").is_some();
            let owner = recoverable
                .then(|| issues::before_label(&self.repo, n).ok())
                .flatten();
            let labeled = issues::label(&self.repo, n).is_ok();
            if let Some(owner) = owner.filter(|_| labeled) {
                if let Ok(event) = issues::label_event(&self.repo, n, &owner) {
                    self.data["claims"][id]["ci_label_event"] = json!(event);
                }
            }
            self.data["claims"][id]["sync"] = json!(if labeled {
                "confirmed"
            } else {
                "failed_or_uncertain"
            });
            self.save()?;
        }
        Ok(self.assignment(id)?.clone())
    }
    fn live(&mut self) -> Result<Value> {
        let grant = &self.data["grant"];
        let rolling = grant["policy"]["base_mode"] == "rolling";
        let head = policy::live(
            grant,
            &self.repo,
            rolling.then_some(&self.data["rolling_head"]),
        )?;
        if rolling && self.data["rolling_head"] != head {
            self.data["rolling_head"] = head.clone();
            self.save()?;
        }
        Ok(head)
    }
    fn claim(&mut self) -> Result<Value> {
        let head = self.live()?;
        let grant = &self.data["grant"];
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
                    || !self.can_rearm(old).unwrap_or(false)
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
            a["base_sha"] = head;
            policy::fresh(p)?;
            self.data["claims"][&id] = a.clone();
            self.save()?;
            a["diagnostics"] = json!(diagnostics);
            return Ok(a);
        }
        Ok(json!({"status":"empty","diagnostics":diagnostics}))
    }
    fn rotate(&mut self, grant: Value) -> Result<Value> {
        // Invalidate pending terminal prompts, including initial authorization.
        self.data["rotation"] = json!(storage::uuid4()?);
        if grant.is_null() && self.data["grant"].is_null() {
            self.save()?;
            return Err("no_active_grant_for_origin".into());
        }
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
        self.data["rolling_head"] = grant["base_sha"].clone();
        self.data["grant"] = grant;
        self.save()?;
        Ok(
            json!({"status":if self.data["grant"].is_null(){"revoked"}else{"authorized"},"repository":self.repo}),
        )
    }
}

// Probe only a generated worktree name. This must not create a queue or
// require a GitHub origin for ordinary interactive worktrees.
pub(crate) fn worktree_id(here: &Path) -> Option<&str> {
    let id = here.file_name()?.to_str()?.strip_prefix("deliver-ready+")?;
    (id.len() == 32
        && id.bytes().all(|b| b.is_ascii_hexdigit())
        && here.parent()?.ends_with(".agents/worktrees"))
    .then_some(id)
}

pub(crate) fn recorded(here: &Path, id: &str) -> Result<Option<(PathBuf, Value)>> {
    let home = std::env::home_dir()
        .and_then(|p| p.canonicalize().ok())
        .ok_or("missing_home")?;
    let root = home.join(".config/deliver/ready");
    let entries = match root.read_dir() {
        Ok(rows) => rows,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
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
            if a["worktree"] != json!(here) || a["claim_id"] != id {
                return Err("wrong_assignment".into());
            }
            return Ok(Some((path.join(format!("flow-{id}.json")), a.clone())));
        }
    }
    Ok(None)
}

pub fn dispatch(
    args: &[&str],
    shadow: bool,
    compact: bool,
    note: &mut Option<Value>,
    normal: impl FnOnce(&mut Option<Value>) -> Result<Value>,
) -> Result<Value> {
    let here = std::env::current_dir().map_err(|_| "missing_workspace")?;
    let reserved = worktree_id(&here);
    if !matches!(args, ["ready", ..] | ["init", "--claim", ..]) {
        let Some(id) = reserved else {
            return normal(note);
        };
        if recorded(&here, id)?.is_none() {
            return normal(note);
        }
    }
    if shadow {
        return Err("native_enforce_required".into());
    }
    if args == ["ready", "--help"] {
        return Ok(
            json!({"expires_at":["RFC3339","never"],"base_modes":["pinned","rolling"],"ready":["accept-base [--from SHA --to SHA --review DIGEST]","authorize --policy FILE","revoke","claim","status","resume --claim ID","block --claim ID --reason CODE","decide --flow FLOW --rev REV --id REQUEST"]}),
        );
    }
    let mut q = Queue::open()?;
    // Revocation must work even when a flow is damaged. Refresh can read
    // that flow or synchronize labels using the grant being withdrawn.
    if args == ["ready", "revoke"] {
        return q.rotate(Value::Null);
    }
    if let ["ready", "accept-base", rest @ ..] = args {
        return q.accept_base(&here, rest);
    }
    if args == ["ready", "status"] && here == q.main {
        q.recover_ci()?;
    }
    q.refresh()?;
    q.save()?;
    match args {
        ["ready", "authorize", "--policy", file] => {
            // Never hold the coordinator lock while waiting for the operator.
            let rotation = q.data["rotation"].clone();
            let dir = q.dir.clone();
            let repo = q.repo.clone();
            drop(q);
            let grant = policy::authorize(file, &repo)?;
            let mut current = Queue::open()?;
            if current.dir != dir || current.data["rotation"] != rotation {
                return Err("grant_changed_during_authorization".into());
            }
            current.refresh()?;
            current.rotate(grant)
        }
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
