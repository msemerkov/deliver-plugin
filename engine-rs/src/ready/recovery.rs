//! A status scan can finish a published claim, never reactivate it or publish.
use super::*;
use std::env;

// The native CLI handles one command per process. Pin gh just as in an active
// claim, without installing a worker session or granting it write access.
pub(super) static STATUS_REPO: OnceLock<String> = OnceLock::new();

impl Queue {
    pub(super) fn recover_ci(&mut self) -> Result<()> {
        let claims = self.data["claims"].as_object().ok_or("invalid_queue")?;
        let ids: Vec<_> = claims
            .iter()
            .filter(|(_, a)| {
                a["status"] == "needs-human"
                    && a["sync"] == "confirmed"
                    && a["ci_block_revision"].is_u64()
                    && a["ci_label_event"].is_u64()
                    && a["generation"] == self.data["grant"]["generation"]
                    && a["policy_digest"] == self.data["grant"]["digest"]
            })
            .map(|(id, _)| id.clone())
            .collect();
        if ids.is_empty() {
            return Ok(());
        }
        STATUS_REPO
            .set(self.repo.clone())
            .map_err(|_| "duplicate_status")?;
        if let Err(reason) = self.live() {
            for id in ids {
                self.data["claims"][id]["ci_recovery_error"] = json!(if identifier(&reason) {
                    &reason
                } else {
                    "grant_unverified"
                });
            }
            return Ok(());
        }
        for id in ids {
            let a = self.assignment(&id)?.clone();
            let result = self.recover_one(&a);
            env::set_current_dir(&self.main).map_err(|_| "workspace_unavailable")?;
            match result {
                Ok(Some(s)) => self.finish_recovery(&id, &s)?,
                Ok(None) => {
                    self.data["claims"][&id]
                        .as_object_mut()
                        .unwrap()
                        .remove("ci_recovery_error");
                }
                Err(reason) => {
                    self.data["claims"][&id]["ci_recovery_error"] = json!(if identifier(&reason) {
                        &reason
                    } else {
                        "ci_unverified"
                    });
                }
            }
        }
        Ok(())
    }

    fn recover_one(&self, a: &Value) -> Result<Option<Value>> {
        let mut s = self.read_flow(a)?.ok_or("flow_unavailable")?;
        let root = Path::new(field(a, "worktree")?);
        if root.ancestors().any(Path::is_symlink)
            || s["worktree"] != a["worktree"]
            || s["branch"] != a["branch"]
            || s["pushed_sha"] != a["pushed_sha"]
            || s["publication"]["commit"] != s["pushed_sha"]
            || !s["publication"]["intent"].is_null()
            || s["gates"]["gate_b"] != "approved"
            || s["forge"] != "github"
        {
            return Err("publication_changed".into());
        }
        env::set_current_dir(root).map_err(|_| "missing_worktree")?;
        let location = workspace::identity()?;
        if location["worktree"] != a["worktree"]
            || location["branch"] != a["branch"]
            || location["main"] != json!(self.main)
        {
            return Err("wrong_assignment".into());
        }
        let lock = workspace::regular(Path::new(".agents/deliver/engine.lock"))
            .map_err(|_| "missing_lock")?;
        use std::os::fd::AsRawFd;
        // SAFETY: lock owns this fd. Never wait for a worker holding the
        // engine lock while we own the queue lock.
        if unsafe { libc::flock(lock.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } != 0 {
            return Err("busy".into());
        }
        if s["config"].get("task_budget").is_some() && crate::budget::report(&s)?["paused"] == true
        {
            return Err("budget_paused".into());
        }
        let rev = a["ci_block_revision"].as_u64().ok_or("invalid_revision")?;
        // A crash between saving the private flow and the queue can leave
        // one accepted sync_ci event. Recheck remote evidence in either case.
        let last = s["journal"]
            .as_array()
            .and_then(|r| r.last())
            .ok_or("invalid_journal")?;
        if !(s["step"] == "ci" && s["revision"] == rev && last["type"] == "ci"
            || s["step"] == "done" && s["revision"] == rev + 1 && last["type"] == "sync_ci")
        {
            return Err("unexpected_history".into());
        }
        crate::reconcile::resume(&mut s)?;
        if s["step"] != "done" || s["ci_status"] != "success" || s["pr_status"] != "open" {
            return Ok(None);
        }
        let grant = &self.data["grant"];
        let ticket = issues::ticket(
            &grant["policy"],
            a["number"].as_u64().ok_or("invalid_issue")?,
            a["ci_label_event"].as_u64(),
        )?;
        if ticket["digest"] != a["digest"] {
            return Err("issue_changed".into());
        }
        policy::fresh(&grant["policy"])?;
        crate::ci::verify_origin(&s)?;
        s["delivery_status"] = json!(crate::event::status(&s));
        crate::state::validate(&s)?;
        s["checksum"] = json!(digest(&s));
        storage::atomic(&self.file(field(a, "claim_id")?), &s)?;
        s.as_object_mut().unwrap().remove("checksum");
        crate::projection::project(&s)?;
        Ok(Some(s))
    }

    fn finish_recovery(&mut self, id: &str, s: &Value) -> Result<()> {
        let a = &mut self.data["claims"][id];
        let n = a["number"].as_u64().ok_or("invalid_issue")?;
        for key in ["revision", "step", "ci_status"] {
            a[key] = s[key].clone();
        }
        for key in ["reason", "blocked_at", "ci_recovery_error"] {
            a.as_object_mut().unwrap().remove(key);
        }
        a["status"] = json!("pr-ready");
        a["sync"] = json!("pending");
        a["ci_recovered_at"] = json!(crate::projection::now());
        // Persist before DELETE. Never retry an uncertain label write.
        self.save()?;
        self.data["claims"][id]["sync"] = json!(if issues::remove_label(&self.repo, n).is_ok() {
            "confirmed"
        } else {
            "failed_or_uncertain"
        });
        self.save()
    }
}
