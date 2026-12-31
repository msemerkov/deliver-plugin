//! Serialize event admission, authoritative journal commit and replay.
use crate::{
    budget,
    canonical::digest,
    chat, context, gate, guards, projection, review,
    state::{self, field},
    storage, transition, view, workspace, Result,
};
use serde_json::{json, Value};
use std::{
    io::{self, IsTerminal, Write},
    path::Path,
};

fn parse(args: &[&str], shadow: bool, command: &str) -> Result<Value> {
    let auto = command != "event";
    let ship = command == "ship";
    let mut req = json!({"command":"event","type":null,"flow":null,"id":null,"rev":null,"observed":null,"mr_id":null,"shadow":shadow});
    let mut it = args.iter().copied();
    while let Some(arg) = it.next() {
        if !auto && !arg.starts_with('-') && req["type"].is_null() {
            req["type"] = json!(arg);
            continue;
        }
        let (key, value) = match arg.split_once('=') {
            Some(pair) => pair,
            None => (
                arg,
                it.next()
                    .filter(|v| !v.starts_with("--"))
                    .ok_or("invalid_argument")?,
            ),
        };
        match key {
            "--flow" => req["flow"] = json!(value),
            "--id" if !ship => req["id"] = json!(value),
            "--rev" => req["rev"] = json!(value.parse::<i64>().map_err(|_| "invalid_argument")?),
            "--polls" if auto => {
                if let Ok(n @ 1..=240) = value.parse::<u32>() {
                    req["polls"] = json!(n);
                } else {
                    return Err(format!("invalid_{command}_options"));
                }
            }
            "--observed" if !auto => req["observed"] = json!(value),
            "--mr-id" if !auto => req["mr_id"] = json!(value),
            _ => return Err("invalid_argument".into()),
        }
    }
    if !auto && req["type"].is_null()
        || (!ship && req["id"].is_null())
        || ["flow", "rev"].iter().any(|k| req[*k].is_null())
    {
        return Err("invalid_argument".into());
    }
    Ok(req)
}

fn require_gate(s: &Value) -> Result<()> {
    let problems = gate::blockers(s)?;
    if !problems.is_empty() {
        return Err(format!("incomplete_gate_evidence:{}", problems.join(",")));
    }
    Ok(())
}
pub fn confirm(s: &Value, kind: &str) -> Result<()> {
    let plan = if s["step"] == "gate_b" && s["config"]["auto_publish"] == true {
        gate::plan(s)?
    } else {
        Value::Null
    };
    let code = digest(&chat::fields(s, &plan))[..6].to_uppercase();
    if !io::stdin().is_terminal() || !io::stderr().is_terminal() {
        return Err("operator_terminal_required".into());
    }
    let mut terminal = io::stderr().lock();
    writeln!(terminal,"{} · {} · revision {} · {}\nVerify files and reports independently. Type to confirm:\n{kind} {code}",field(s,"branch")?,field(s,"step")?,s["revision"],&field(s,"snapshot")?[..12]).map_err(|_|"operator_terminal_required")?;
    let mut line = String::new();
    io::stdin()
        .read_line(&mut line)
        .map_err(|_| "confirmation_mismatch")?;
    if line.strip_suffix('\n').unwrap_or(&line) != format!("{kind} {code}") {
        return Err("confirmation_mismatch".into());
    }
    Ok(())
}

fn simulate(s: &mut Value, req: &Value, step: &str, kind: &str) -> Result<Value> {
    let raw = req["observed"]
        .as_str()
        .filter(|v| !v.is_empty())
        .unwrap_or("{}");
    let observed: Value = serde_json::from_str(raw).map_err(|_| "invalid_json")?;
    let fields = observed.as_object().ok_or("invalid_observation")?;
    let root = std::env::current_dir().map_err(|_| "workspace_unavailable")?;
    let mut event = workspace::evidence(s, &workspace::initial(&root, None)?)?;
    event.as_object_mut().unwrap().extend(fields.clone());
    event["trusted"] = json!(true);
    event["flow_id"] = s["flow_id"].clone();
    event["gate"] = json!(step);
    transition::apply(s, step, kind, &event)?;
    if let Some(next) = observed
        .get("next_step")
        .filter(|v| !v.is_null() && *v != "" && **v != s["step"])
    {
        let divergence = json!({"revision":s["journal"].as_array().unwrap().len(),"observed":next,"expected":s["step"]});
        if s.get("divergences").is_none() {
            s["divergences"] = json!([])
        }
        s["divergences"]
            .as_array_mut()
            .ok_or("invalid_state")?
            .push(divergence);
    }
    Ok(observed)
}

pub fn policy_decision(
    s: Value,
    req: &Value,
    compact: bool,
    note: &mut Option<Value>,
) -> Result<Value> {
    commit(
        s,
        req,
        Origin::Policy,
        &crate::plugin_root()?,
        compact,
        note,
    )
}
enum Origin<'a> {
    Policy,
    Direct,
    Ship,
    Run,
    Chat(&'a chat::Reply),
}

fn execute(
    s: &mut Value,
    step: &str,
    kind: &str,
    note: &mut Option<Value>,
    git: &mut Option<Value>,
    origin: Origin<'_>,
    stamp: &mut String,
) -> Result<Value> {
    if !view::expected(step, s["ci_status"] == "failed").contains(&kind) {
        return Err("unexpected_event".into());
    }
    if kind == "abort" {
        if !s["publication"]["intent"].is_null() && s["publication"]["intent"] != json!({}) {
            return Err("publication_requires_reconciliation".into());
        }
        transition::apply(s, step, kind, &json!({}))?;
        return Ok(json!({}));
    }
    let inspect = |s: &Value| {
        if kind == "ci" {
            workspace::initial(
                &std::env::current_dir().map_err(|_| "workspace_unavailable")?,
                None,
            )
        } else {
            workspace::inspect(s)
        }
    };
    let now = inspect(s)?;
    if matches!(origin, Origin::Run) {
        *git = Some(guards::checked(s, &now)?)
    }
    let mut e = workspace::evidence(s, &now)?;
    e["type"] = json!(kind);
    let action = if kind == "invalidate"
        && matches!(
            step,
            "red" | "tests" | "implement" | "spike" | "contract" | "spec"
        ) {
        step
    } else {
        kind
    };
    guards::guard(s, &now, action)?;
    if matches!(kind, "red" | "green") {
        crate::checks::apply(s, &now, &mut e, kind, note)?;
        s["before"] = now;
        return Ok(e);
    }
    if matches!(kind, "contract" | "spec") {
        let key = format!("{kind}s");
        for path in s["config"][key].as_array().ok_or("invalid_config")? {
            if !workspace::safe_relative(path.as_str().ok_or("unsafe_path")?)?.is_file() {
                return Err(format!("missing_{kind}"));
            }
        }
    }
    if matches!(kind, "approve" | "reject") {
        if ["snapshot", "spec_hash", "contract_hash"]
            .iter()
            .any(|k| s[*k] != e[*k])
        {
            return Err("stale_evidence".into());
        }
        let gate_b = kind == "approve" && step == "gate_b";
        if gate_b {
            require_gate(s)?
        }
        if matches!(origin, Origin::Policy) {
            e["policy"] = crate::ready::flow::evidence(s)?;
        } else if let Origin::Chat(reply) = origin {
            reply.witness(s, &mut e)?;
        } else {
            confirm(s, kind)?;
        }
        e["gate"] = json!(step);
        e["trusted"] = json!(true);
        e["flow_id"] = s["flow_id"].clone();
    }
    if kind == "ci" {
        e["sha"] = s["pushed_sha"].clone();
        let observed = if s.get("claim").is_some() {
            crate::ready::recheck_ci(s)?;
            crate::ready::ci_retry::observe(s, stamp, matches!(origin, Origin::Ship))?
        } else {
            crate::ci::observe(s)?
        };
        e.as_object_mut()
            .unwrap()
            .extend(observed.as_object().unwrap().clone());
    }
    if matches!(kind, "review" | "spec_review") {
        review::collect(s, &mut e)?
    }
    if matches!(kind, "approve" | "reject" | "review" | "spec_review" | "ci") {
        let after = inspect(s)?;
        if now != after
            || workspace::evidence(s, &after)?
                .as_object()
                .unwrap()
                .iter()
                .any(|(k, v)| e[k] != *v)
        {
            return Err("changed_during_action".into());
        }
        if kind == "approve" && step == "gate_b" {
            require_gate(s)?
        }
    }
    if kind == "fix_ci" {
        e["intervention"] = json!(true)
    }
    transition::apply(s, step, kind, &e)?;
    if kind == "ci" {
        crate::ci::outcome(s, &e)?;
        if e["status"] == "failed" && crate::reconcile::legacy(s) {
            s["step"] = json!("blocked");
            s["reason"] = json!("legacy_failure_requires_reassessment");
        }
    }
    if kind == "review" && s["step"] == "gate_b" {
        review::seal(s, &mut e)?
    }
    s["before"] = now;
    Ok(e)
}

pub fn status(s: &Value) -> &'static str {
    if s["step"] == "aborted" {
        "aborted"
    } else if s["pr_status"] == "closed" {
        "closed"
    } else if s["step"] == "blocked"
        || matches!(
            s["ci_status"].as_str(),
            Some("failed" | "canceled" | "manual")
        )
    {
        "blocked"
    } else if s["step"] == "done" && s["ci_status"] == "success" {
        match s["pr_status"].as_str() {
            Some("merged") => "completed",
            Some("open") => "awaiting_merge",
            _ => "unverified",
        }
    } else {
        "in_progress"
    }
}

pub fn sync_chat(
    shadow: bool,
    compact: bool,
    root: &Path,
    note: &mut Option<Value>,
) -> Result<Value> {
    if shadow {
        return Err("shadow_chat_forbidden".into());
    }
    let _lock = storage::lock()?;
    let s = state::load(false)?;
    let reply = chat::latest(&s, root)?;
    record_chat_locked(s, reply, root, compact, note)
}

// The caller holds engine.lock from state load through projection.
pub fn record_chat_locked(
    s: Value,
    reply: chat::Reply,
    root: &Path,
    compact: bool,
    note: &mut Option<Value>,
) -> Result<Value> {
    let id = format!("chat-{}", s["revision"]);
    if s["journal"]
        .as_array()
        .unwrap()
        .iter()
        .any(|r| r["event_id"] == id)
    {
        return Err("conflicting_event_id".into());
    }
    let req = json!({"command":"event","type":reply.kind(),"flow":s["flow_id"],"rev":s["revision"],"id":id,"observed":null,"mr_id":null,"shadow":false});
    commit(s, &req, Origin::Chat(&reply), root, compact, note)
}

pub fn run(
    args: &[&str],
    shadow: bool,
    compact: bool,
    root: &Path,
    note: &mut Option<Value>,
) -> Result<Value> {
    let auto = args[0] == "run";
    let mut req = parse(&args[1..], shadow, args[0])?;
    let polls = req
        .as_object_mut()
        .unwrap()
        .remove("polls")
        .and_then(|v| v.as_u64())
        .unwrap_or(120);
    let id = field(&req, "id")?;
    let valid_id = (1..=128).contains(&id.len())
        && id
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"_.-".contains(&c));
    if auto && (shadow || !valid_id) {
        return Err("invalid_run_options".into());
    }
    let _lock = storage::lock()?;
    let s = state::load(shadow)?;
    if !valid_id || req["flow"] != s["flow_id"] {
        return Err("invalid_flow_or_event_id".into());
    }
    let previous = s["journal"]
        .as_array()
        .unwrap()
        .iter()
        .find(|r| r["event_id"] == id);
    // run and event must share one request digest, even after the step advances.
    if auto {
        if let Some(prev) = previous {
            if !matches!(prev["type"].as_str(), Some("red" | "green"))
                || req["rev"].as_i64().and_then(|v| v.checked_add(1)) != prev["revision"].as_i64()
            {
                return Err("conflicting_event_id".into());
            }
            req["type"] = prev["type"].clone();
        } else {
            if req["rev"] != s["revision"] {
                return Err("stale_revision".into());
            }
            match field(&s, "step")? {
                "red" | "green" => req["type"] = s["step"].clone(),
                "ci" => {
                    drop(_lock);
                    return poll(
                        field(&req, "flow")?,
                        s["revision"].as_u64().unwrap(),
                        polls,
                        false,
                        root,
                        compact,
                        note,
                    );
                }
                _ => {
                    let mut result = view::next(&s, root, compact)?;
                    result["operation"] = json!("inspect");
                    result["git"] = guards::checked(&s, &workspace::inspect(&s)?)?;
                    return Ok(result);
                }
            }
        }
    }
    if let Some(row) = previous {
        let request = digest(&req);
        if row["request"] != request {
            return Err("conflicting_event_id".into());
        }
        projection::project(&s)?;
        let mut result = view::next(&s, root, compact)?;
        result["duplicate"] = json!(true);
        if auto {
            result["operation"] = req["type"].clone()
        }
        return Ok(result);
    }
    if s["revision"] != req["rev"] {
        return Err("stale_revision".into());
    }
    commit(
        s,
        &req,
        if auto { Origin::Run } else { Origin::Direct },
        root,
        compact,
        note,
    )
}

pub fn ship(
    args: &[&str],
    shadow: bool,
    compact: bool,
    root: &Path,
    note: &mut Option<Value>,
) -> Result<Value> {
    if shadow {
        return Err("invalid_ship_options".into());
    }
    let req = parse(args, shadow, "ship")?;
    let flow = field(&req, "flow")?;
    let mut rev = req["rev"].as_u64().ok_or("stale_ship_request")?;
    {
        let _lock = storage::lock()?;
        let s = state::load(false)?;
        if s["flow_id"] != flow || s["revision"] != rev {
            return Err("stale_ship_request".into());
        }
        match field(&s, "step")? {
            "publish" => {
                let id = format!("ship-published-{rev}");
                if s["journal"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .any(|r| r["event_id"] == id)
                {
                    return Err("conflicting_event_id".into());
                }
                let event = json!({"command":"ship","type":"published","flow":flow,"rev":rev,"id":id,"observed":null,"mr_id":null,"shadow":false});
                let result = commit(s, &event, Origin::Direct, root, compact, note)?;
                if result["task_budget"]["paused"] == true {
                    return Ok(result);
                }
                rev += 1;
            }
            "ci" => (),
            _ => return Err("unexpected_ship_step".into()),
        }
    }
    let mut result = poll(
        flow,
        rev,
        req["polls"].as_u64().unwrap_or(120),
        true,
        root,
        compact,
        note,
    )?;
    result
        .as_object_mut()
        .unwrap()
        .retain(|key, _| key != "operation" && key != "observations");
    Ok(result)
}

// Release the workflow lock between samples. A competing event invalidates the batch.
fn poll(
    flow: &str,
    start: u64,
    polls: u64,
    ship: bool,
    root: &Path,
    compact: bool,
    note: &mut Option<Value>,
) -> Result<Value> {
    let mut cancellations = 0;
    for offset in 0..polls {
        let rev = start + offset;
        let (mut out, github, notice) = {
            let _lock = storage::lock()?;
            let s = state::load(false)?;
            if s["flow_id"] != flow || s["revision"] != rev {
                return Err("stale_ship_request".into());
            }
            if s["step"] != "ci" {
                return Err("unexpected_run_step".into());
            }
            let github = s["forge"] == "github";
            let id = format!("ship-ci-{rev}");
            if s["journal"]
                .as_array()
                .unwrap()
                .iter()
                .any(|r| r["event_id"] == id)
            {
                return Err("conflicting_event_id".into());
            }
            let req = json!({"command":"event","type":"ci","flow":flow,"rev":rev,"id":id,"observed":null,"mr_id":null,"shadow":false});
            let notice = (offset + 1 == polls && s["mode"] == "enforce")
                .then(|| crate::alerts::notice_fields(&s));
            (
                commit(
                    s,
                    &req,
                    if ship { Origin::Ship } else { Origin::Direct },
                    root,
                    compact,
                    note,
                )?,
                github,
                notice,
            )
        };
        let status = field(&out, "ci_status")?;
        cancellations = if status == "canceled" {
            cancellations + 1
        } else {
            0
        };
        let grace = github && (1..3).contains(&cancellations);
        if offset + 1 == polls
            || out["task_budget"]["paused"] == true
            || (!grace && !matches!(status, "running" | "pending"))
        {
            if let Some(row) = notice.and_then(|row| crate::alerts::stall(row, &out, polls)) {
                crate::alerts::emit(&row, "stalled");
            }
            out["operation"] = json!("ci");
            out["observations"] = json!(offset + 1);
            return Ok(out);
        }
        std::thread::sleep(std::time::Duration::from_secs(15));
    }
    Err("invalid_run_options".into())
}

pub fn resume(shadow: bool, compact: bool, root: &Path, note: &mut Option<Value>) -> Result<Value> {
    let _lock = storage::lock()?;
    let mut s = state::load(shadow)?;
    // The session change is provisional until the operation succeeds.
    let original = digest(&s);
    let active = !matches!(field(&s, "step")?, "done" | "aborted");
    let sid = budget::session(&s);
    let changed = active && !sid.is_empty() && s["session_id"] != sid;
    let mut pending_main = false;
    if s["pushed_sha"].is_null() || s["step"] == "publish" {
        if let Err(why) = workspace::inspect(&s) {
            if why != "main_confirmation_required" || !changed || !budget::metered(&s) {
                return Err(why);
            }
            pending_main = true;
        }
    }
    if changed {
        budget::bind(&mut s, &sid)?;
        s["session_changed"] = json!(true);
    }
    let paused = !pending_main
        && s["config"].get("task_budget").is_some()
        && budget::report(&s)?["paused"] == true;
    if !shadow && active && !pending_main && !paused {
        let action = if s["step"] == "publish"
            && s["publication"].as_object().is_some_and(|p| !p.is_empty())
            && chat::authorized(&s)?
        {
            Some(("ship", "published", "recover-published"))
        } else if s["forge"] == "github"
            && !s["pushed_sha"].is_null()
            && !crate::reconcile::legacy(&s)
        {
            if s["step"] == "ci" {
                Some(("event", "ci", "resume-ci"))
            } else {
                crate::reconcile::resume(&mut s)?;
                None
            }
        } else {
            None
        };
        if let Some((command, kind, prefix)) = action {
            let id = format!("{prefix}-{}", s["revision"]);
            if s["journal"]
                .as_array()
                .unwrap()
                .iter()
                .any(|r| r["event_id"] == id)
            {
                return Err("conflicting_event_id".into());
            }
            let req = json!({"command":command,"type":kind,"flow":s["flow_id"],"rev":s["revision"],"id":id,
                "observed":null,"mr_id":null,"shadow":false});
            return commit_from(s, &req, Origin::Direct, root, compact, note, original);
        }
    }
    finish(&mut s, &original, root, compact)
}
fn commit(
    s: Value,
    req: &Value,
    origin: Origin<'_>,
    root: &Path,
    compact: bool,
    note: &mut Option<Value>,
) -> Result<Value> {
    let stamp = digest(&s);
    commit_from(s, req, origin, root, compact, note, stamp)
}

fn commit_from(
    mut s: Value,
    req: &Value,
    origin: Origin<'_>,
    root: &Path,
    compact: bool,
    note: &mut Option<Value>,
    mut original: String,
) -> Result<Value> {
    let shadow = req["shadow"] == true;
    let request = digest(req);
    let path = if shadow {
        Path::new(".agents/deliver/shadow.json")
    } else {
        crate::ready::state_path()
    };
    let id = field(req, "id")?;
    let kind = field(req, "type")?;
    if kind != "abort" {
        context::checkpoint(&mut s, path, note, &mut original)?
    }

    let step = field(&s, "step")?.to_owned();
    let mut git = None;
    let policy = matches!(origin, Origin::Policy);
    if s.get("claim").is_some()
        && ((matches!(kind, "approve" | "reject") && !policy)
            || (kind == "published" && req["command"] != "ship")
            || matches!(kind, "fix_ci" | "abort"))
    {
        return Err("policy_decision_required".into());
    }
    let from_chat = matches!(origin, Origin::Chat(..));
    let e = if shadow {
        simulate(&mut s, req, &step, kind)?
    } else {
        if !req["observed"].is_null() {
            return Err("observation_in_enforce".into());
        }
        if kind == "published" {
            crate::publish::execute(&mut s, req, &mut original, note)?
        } else {
            execute(&mut s, &step, kind, note, &mut git, origin, &mut original)?
        }
    };
    if let Some(checks) = e.get("checks") {
        s["last_checks"] = checks.clone()
    }
    let source = if policy || e["authorization"] == "policy" {
        "policy"
    } else if from_chat {
        "chat_hook"
    } else if shadow {
        "shadow"
    } else if matches!(kind, "approve" | "reject")
        || kind == "published" && e["authorization"] != "chat_gate_b"
    {
        "operator"
    } else {
        "engine"
    };
    let mut reason = s
        .get("reason")
        .or_else(|| e.get("status"))
        .cloned()
        .unwrap_or(json!("ok"));
    if s["step"] != "blocked" {
        if e["passed"] == false {
            reason = json!("check_failed")
        } else if e["verdict"] == "OBJECTIONS" {
            reason = json!("objections")
        }
    }
    let revision = s["journal"].as_array().unwrap().len();
    let row = json!({"event_id":id,"request":request,"type":kind,"step":step,"next_step":s["step"],"revision":revision,
 "source":source,"outcome":"accepted","reason":reason,"at":projection::now(),"evidence":e});
    s["journal"].as_array_mut().unwrap().push(row);
    s["revision"] = json!(revision);
    let mut out = finish(&mut s, &original, root, compact)?;
    if let Some(g) = git {
        out["git"] = g;
        out["operation"] = json!(kind);
        if compact && kind == "red" {
            out["expected_failure"] = json!(true)
        }
        if compact && kind == "green" {
            let failed: Vec<_> = s["last_checks"]
                .as_object()
                .unwrap()
                .iter()
                .filter(|(_, r)| {
                    r["required"] == true && r["exit"] != 0 && r["reason"] != "expected_failure"
                })
                .map(|(k, _)| k)
                .collect();
            if !failed.is_empty() {
                out["failed_checks"] = json!(failed)
            }
        }
    }
    Ok(out)
}

fn finish(s: &mut Value, original: &str, root: &Path, compact: bool) -> Result<Value> {
    let shadow = s["mode"] == "shadow";
    let path = if shadow {
        Path::new(".agents/deliver/shadow.json")
    } else {
        crate::ready::state_path()
    };
    s["delivery_status"] = json!(status(s));
    let budget_status = if s["config"].get("task_budget").is_some() {
        let mut sample = None;
        let report = budget::evaluate(s, &mut sample)?;
        if let Some(value) = sample {
            s["budget_sample"] = value
        }
        Some(report)
    } else {
        None
    };
    state::validate(s)?;
    s["checksum"] = json!(digest(s));
    storage::atomic_checked(path, s, || {
        if digest(&state::load(shadow)?) != original {
            return Err("stale_revision".into());
        }
        Ok(())
    })?;
    s.as_object_mut().unwrap().remove("checksum");
    projection::project(s)?;
    crate::alerts::notify(s, false);
    view::project(s, root, compact, budget_status)
}
