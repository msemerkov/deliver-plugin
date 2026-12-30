use super::*;
use crate::{state, view};

pub fn binding(a: &Value) -> Value {
    view::select(
        a,
        "claim_id generation policy_digest number digest template base_sha branch worktree",
    )
}

pub fn verify(grant: &Value, a: &Value) -> Result<()> {
    if grant["generation"] != a["generation"] || grant["digest"] != a["policy_digest"] {
        return Err("revoked_claim".into());
    }
    let location = workspace::identity()?;
    if a["worktree"] != location["worktree"]
        || a["branch"] != location["branch"]
        || Path::new(".agents/deliver/state.json")
            .try_exists()
            .map_err(|_| "invalid_state")?
    {
        return Err("wrong_assignment".into());
    }
    if grant["policy"]["base_mode"] == "rolling" {
        let mut queue = Queue::open()?;
        if queue.data["grant"] != *grant {
            return Err("revoked_claim".into());
        }
        queue.live()?;
    } else {
        policy::live(grant, &policy::origin()?, None)?;
    }
    let ticket = issues::eligible(
        &grant["policy"],
        a["number"].as_u64().ok_or("invalid_issue")?,
    )?;
    if ticket["digest"] != a["digest"] {
        return Err("issue_changed".into());
    }
    policy::scope(grant, a)
}

fn init(grant: &Value, a: &Value, host: &str, compact: bool) -> Result<Value> {
    let _lock = storage::lock()?;
    let req =
        json!({"command":"init","claim":binding(a),"host":host,"data_class":"live","shadow":false});
    if crate::budget::session(&req).trim().is_empty() {
        return Err("claim_session_required".into());
    }
    let path = state_path();
    if path.try_exists().map_err(|_| "invalid_state")? {
        let s = state::load(false)?;
        if s["host"] != host || s["claim"] != binding(a) {
            return Err("conflicting_init".into());
        }
        crate::initialize::recover(path, &req)?;
        return view::next(&s, &crate::plugin_root()?, compact);
    }
    if gate::git(&["rev-parse", "HEAD"])? != a["base_sha"] {
        return Err("wrong_claim_base".into());
    }
    let mut s = policy::claim_state(grant, a)?;
    s["claim"] = binding(a);
    crate::initialize::create(s, &req, false, path, &crate::plugin_root()?, compact, None)
}

fn review(s: &Value, kind: &str) -> Result<()> {
    let row = s["journal"]
        .as_array()
        .ok_or("invalid_journal")?
        .iter()
        .rev()
        .find(|r| r["type"] == kind)
        .ok_or("missing_review")?;
    // Verify the exact original documents. Re-running lint or merging again
    // would overwrite the sealed artifacts with newly timestamped ones.
    let evidence = &row["evidence"];
    let artifacts = evidence["report_artifacts"]
        .as_object()
        .filter(|o| !o.is_empty())
        .ok_or("missing_review_artifacts")?;
    for (name, hash) in artifacts {
        let file = workspace::safe_relative(name)?;
        let doc = crate::review::read_report(&file).map_err(|_| "missing_review_artifact")?;
        if digest(&doc) != *hash {
            return Err("review_artifact_changed".into());
        }
    }
    if evidence["spec_hash"] != s["spec_hash"]
        || evidence["verdict"] != "NO_OBJECTIONS"
        || evidence["deviations"]
            .as_array()
            .is_some_and(|a| !a.is_empty())
    {
        return Err("review_changed_or_unresolved".into());
    }
    Ok(())
}

pub fn evidence(s: &Value) -> Result<Value> {
    if matches!(s["step"].as_str(), Some("gate_a" | "gate_b" | "publish")) && s["route"] != "light"
    {
        review(s, "spec_review")?
    }
    let mut proof = view::select(s, "snapshot spec_hash contract_hash diff_base claim");
    proof["journal_hash"] = json!(digest(&s["journal"]));
    if s["step"] == "gate_b" || s["step"] == "publish" {
        review(s, "review")?;
        let mapping = crate::matrix::load(s)?.ok_or("missing_matrix")?;
        let rows = s["journal"].as_array().ok_or("invalid_journal")?;
        let current = view::matrix(s, rows)?.ok_or("missing_green_matrix")?;
        let green = rows
            .iter()
            .rev()
            .find(|r| r["type"] == "green")
            .ok_or("missing_green")?;
        if current["status"] != "current"
            || current["covered"].as_array().is_none_or(Vec::is_empty)
            || current["uncovered"] != json!([])
            || green["evidence"]["mapping_hash"] != digest(&mapping)
            || !state::sha(&s["last_checks"]["test"]["report_sha256"], false)
            || green["evidence"]["matrix"]["report_sha256"]
                != s["last_checks"]["test"]["report_sha256"]
        {
            return Err("unverified_traceability".into());
        }
        proof["mapping_hash"] = green["evidence"]["mapping_hash"].clone();
        proof["plan"] = gate::sealed_plan(s)?;
        proof["files"] = gate::files(s)?;
        proof["checks_hash"] = json!(digest(&s["last_checks"]));
        for item in gate::checks(s)? {
            if item["required"] == true && !gate::artifacts(&s["last_checks"][field(&item, "id")?])
            {
                return Err("stale_check_artifact".into());
            }
        }
        if s["spec_order"] == "tests-first" && !gate::artifacts(&s["red_evidence"]) {
            return Err("stale_red_artifact".into());
        }
    }
    Ok(proof)
}

pub fn publication(s: &Value) -> Result<()> {
    let mut before = s.clone();
    let decision = before["journal"]
        .as_array_mut()
        .and_then(Vec::pop)
        .ok_or("policy_gate_required")?;
    if decision["source"] != "policy"
        || decision["step"] != "gate_b"
        || decision["type"] != "approve"
        || decision["evidence"]["policy"] != evidence(&before)?
    {
        return Err("policy_publication_changed".into());
    }
    Ok(())
}

fn decide(
    flow: &str,
    rev: &str,
    id: &str,
    compact: bool,
    note: &mut Option<Value>,
) -> Result<Value> {
    let _lock = storage::lock()?;
    let s = state::load(false)?;
    if !identifier(id) || s["flow_id"] != flow {
        return Err("invalid_flow_or_event_id".into());
    }
    let rev = rev.parse::<u64>().map_err(|_| "invalid_revision")?;
    let request = json!({"command":"ready decide","type":"approve","flow":flow,"rev":rev,"id":id,"shadow":false});
    if let Some(row) = s["journal"]
        .as_array()
        .unwrap()
        .iter()
        .find(|r| r["event_id"] == id)
    {
        if row["source"] != "policy" || row["request"] != digest(&request) {
            return Err("conflicting_event_id".into());
        }
        let mut out = view::next(&s, &crate::plugin_root()?, compact)?;
        out["duplicate"] = json!(true);
        return Ok(out);
    }
    if s["revision"] != rev {
        return Err("stale_revision".into());
    }
    if !field(&s, "step")?.starts_with("gate_") {
        return Err("not_at_gate".into());
    }
    crate::event::policy_decision(s, &request, compact, note)
}

impl Queue {
    pub(super) fn execute(
        self,
        id: &str,
        args: &[&str],
        compact: bool,
        note: &mut Option<Value>,
        normal: impl FnOnce(&mut Option<Value>) -> Result<Value>,
    ) -> Result<Value> {
        let a = self.assignment(id)?.clone();
        let grant = self.data["grant"].clone();
        SESSION
            .set(Session {
                path: self.file(id),
                grant: grant.clone(),
                claim: a.clone(),
            })
            .map_err(|_| "duplicate_session")?;
        // A worker may spend minutes in checks or waiting for CI. Keep the
        // engine lock per worktree, taking the coordinator lock only at commit.
        let path = self.dir.clone();
        drop(self);
        let decision = matches!(args, ["ready", "decide", ..]);
        let mut audit=view::select(&a,"claim_id generation number policy_digest flow_id revision step snapshot spec_hash contract_hash");
        let result = (|| {
            if decision {
                audit["gate"] = a["step"].clone();
                audit["artifacts_hash"] = json!(digest(&view::select(
                    &a,
                    "snapshot spec_hash contract_hash"
                )));
            }
            if let ["ready", "decide", "--flow", flow, "--rev", rev, "--id", request] = args {
                if identifier(flow) && identifier(request) && rev.parse::<u64>().is_ok() {
                    audit["attempt"] = json!({"flow":flow,"revision":rev,"request":request});
                } else {
                    audit["malformed_request_hash"] = json!(digest(&json!([flow, rev, request])))
                }
                if let Ok(s) = state::load(false) {
                    let row = s["journal"].as_array().and_then(|rows| {
                        rows.iter()
                            .find(|r| r["event_id"] == *request && r["source"] == "policy")
                    });
                    audit["gate"] = row.map_or_else(|| s["step"].clone(), |r| r["step"].clone());
                    audit["artifacts_hash"] = row.map_or_else(
                        || json!(digest(&s["journal"])),
                        |r| r["evidence"]["policy"]["journal_hash"].clone(),
                    );
                }
            }
            if a["status"] != "claimed" {
                return Err("inactive_claim".into());
            }
            if matches!(
                args,
                ["next" | "status" | "evidence" | "matrix" | "analyze", ..]
            ) {
                return normal(note);
            }
            verify(&grant, &a)?;
            drop(write_lock()?);
            match args {
                ["init", "--claim", claim, "--host", host]
                    if *claim == id
                        && matches!(
                            *host,
                            "local" | "test" | "kimi-code" | "codex" | "claude" | "antigravity"
                        ) =>
                {
                    init(&grant, &a, host, compact)
                }
                ["ready", "decide", "--flow", flow, "--rev", rev, "--id", request] => {
                    decide(flow, rev, request, compact, note)
                }
                ["event" | "ship" | "run" | "preflight" | "handoff" | "read" | "git-check", ..] => {
                    normal(note)
                }
                _ => Err("unsupported_claim_operation".into()),
            }
        })();
        let mut queue = Queue::open()?;
        if queue.dir != path {
            return Err("repository_changed".into());
        }
        queue.refresh()?;
        if decision {
            audit["at"] = json!(crate::projection::now());
            audit["result"] = json!(if result.is_ok() {
                "accepted"
            } else {
                "refused"
            });
            audit["reason"] = json!(result.as_ref().err().map_or("ok", |e| e
                .split(':')
                .next()
                .filter(|x| identifier(x))
                .unwrap_or("error")));
            queue.data["audit"]
                .as_array_mut()
                .ok_or("invalid_queue")?
                .push(audit);
        }
        if let Err(e) = &result {
            let reason = e.split(':').next().unwrap_or("failure");
            if !matches!(
                reason,
                "inactive_claim"
                    | "claim_session_changed"
                    | "claim_session_required"
                    | "not_at_gate"
                    | "stale_revision"
                    | "stale_ship_request"
                    | "conflicting_event_id"
                    | "invalid_flow_or_event_id"
                    | "invalid_argument"
                    | "unsupported_claim_operation"
                    | "unexpected_event"
                    | "invalid_revision"
                    | "policy_decision_required"
            ) {
                queue.block(
                    id,
                    if identifier(reason) {
                        reason
                    } else {
                        "reconciliation_required"
                    },
                )?;
            }
        } else if result
            .as_ref()
            .is_ok_and(|v| v["task_budget"]["paused"] == true)
        {
            queue.block(id, "budget_paused")?;
        }
        queue.save()?;
        result
    }
}
