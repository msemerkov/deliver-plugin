//! Read a complete usage sample or retain previous totals and pause.
//! No budget checkpoint is written by next.
use crate::{canonical::digest, gate::hash, workspace, Result};
use bigdecimal::{BigDecimal, ToPrimitive};
use chrono::{DateTime, NaiveDateTime, SecondsFormat, Utc};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    env,
    io::{BufRead, BufReader},
    path::Path,
    time::SystemTime,
};

const INVALID: &str = "usage_unavailable";
pub fn timestamp(v: &Value) -> Result<DateTime<Utc>> {
    let text = v.as_str().ok_or(INVALID)?;
    DateTime::parse_from_rfc3339(text)
        .map(|d| d.to_utc())
        .or_else(|_| {
            NaiveDateTime::parse_from_str(text, "%Y-%m-%dT%H:%M:%S%.f").map(|d| d.and_utc())
        })
        .map_err(|_| INVALID.into())
}
pub fn iso(d: DateTime<Utc>) -> String {
    d.to_rfc3339_opts(
        if d.timestamp_subsec_micros() == 0 {
            SecondsFormat::Secs
        } else {
            SecondsFormat::Micros
        },
        false,
    )
}

fn actor(meta: &Value, record: &Value) -> String {
    let sub = &meta["source"]["subagent"];
    if record["model"] == "codex-auto-review" || sub["other"] == "guardian" {
        return "auto_review".into();
    }
    let spawn = &sub["thread_spawn"];
    if spawn.as_object().is_some_and(|o| !o.is_empty())
        || meta["parent_thread_id"]
            .as_str()
            .is_some_and(|x| !x.is_empty())
    {
        let path = spawn["agent_path"]
            .as_str()
            .filter(|v| !v.is_empty())
            .or_else(|| meta["agent_path"].as_str())
            .unwrap_or("");
        let name = path.rsplit('/').next().unwrap_or("");
        let name = name.strip_prefix("deliver-").unwrap_or(name);
        let short = name.trim_end_matches(|c: char| c.is_ascii_digit());
        let name = if short.len() < name.len() {
            short.strip_suffix(['-', '_']).unwrap_or(short)
        } else {
            name
        };
        return match name {
            "impl" => "implementer",
            "test" => "tester",
            "review" => "reviewer",
            "implementer"
            | "tester"
            | "reviewer"
            | "code-reviewer"
            | "correctness-reviewer"
            | "spec-reviewer"
            | "spec-linter" => name,
            _ => "subagent_other",
        }
        .into();
    }
    "main".into()
}

fn counts(u: &Value) -> Result<Value> {
    let value = |k: &str| u[k].as_u64().ok_or(INVALID);
    let (i, c, o) = (
        value("input_tokens")?,
        value("cached_input_tokens")?,
        value("output_tokens")?,
    );
    let total = i.checked_add(o).ok_or(INVALID)?;
    if c > i || u.get("total_tokens").is_some_and(|v| v != total) {
        return Err(INVALID.into());
    }
    Ok(
        json!({"calls":1,"input_tokens":i,"cached_input_tokens":c,"uncached_input_tokens":i-c,"output_tokens":o,"total_tokens":total}),
    )
}

#[derive(Default)]
struct Usage {
    selected: BTreeSet<(String, String)>,
    parents: BTreeSet<(String, String)>,
    seen: BTreeMap<String, Value>,
    actors: BTreeMap<String, BTreeMap<String, u64>>,
    costs: BTreeMap<String, BigDecimal>,
    missing: BTreeSet<String>,
}

impl Usage {
    fn read(
        &mut self,
        path: &Path,
        doc: &Value,
        start: DateTime<Utc>,
        now: DateTime<Utc>,
    ) -> Result<()> {
        records(
            path,
            timestamp,
            |Record {
                 rid,
                 sid,
                 turn,
                 tid,
                 at,
                 who,
                 tool,
                 counters,
             }| {
                let key = (sid.to_owned(), turn.to_owned());
                if !self.selected.contains(&key) || at < start {
                    return Ok(());
                }
                if at > now {
                    return Err("future_record".into());
                }

                let group = match who.as_str() {
                    "main" => {
                        if tid != sid {
                            return Err("unbound_main".into());
                        }
                        self.parents.insert(key);
                        "main"
                    }
                    "auto_review" => "auto_review",
                    _ => "subagents",
                }
                .to_owned();
                let fingerprint = digest(&json!([iso(at), sid, turn, tid, who, tool, counters]));
                let response = hash(rid);
                if let Some(old) = self.seen.get(&response) {
                    if old["record"] != fingerprint {
                        return Err("conflicting_response".into());
                    }
                    return Ok(());
                }
                let price = &doc["cost_usd"][rid];
                if price.is_null() {
                    self.missing.insert(group.clone());
                } else {
                    if price.as_f64().is_none_or(|v| v < 0.) {
                        return Err("invalid_cost".into());
                    }
                    *self.costs.entry(group.clone()).or_default() += price
                        .to_string()
                        .parse::<BigDecimal>()
                        .map_err(|_| "invalid_cost")?;
                }
                self.seen
                    .insert(response, json!({"record":fingerprint,"cost":price}));
                let actor = self.actors.entry(group).or_default();
                for (k, v) in counters.as_object().unwrap() {
                    let sum = actor.entry(k.clone()).or_default();
                    *sum = sum.checked_add(v.as_u64().unwrap()).ok_or(INVALID)?;
                }
                Ok(())
            },
        )
    }
}

pub struct Record<'a> {
    pub rid: &'a str,
    pub sid: &'a str,
    pub turn: &'a str,
    pub tid: &'a str,
    pub at: DateTime<Utc>,
    pub who: String,
    pub tool: String,
    pub counters: Value,
}

// Visit each local response once per file. Consumers choose their own
// time windows and deduplication scope. Never forward messages or arguments.
pub fn records(
    path: &Path,
    parse_time: fn(&Value) -> Result<DateTime<Utc>>,
    mut visit: impl FnMut(Record<'_>) -> Result<()>,
) -> Result<()> {
    if !path.is_file() {
        return Err("missing_rollout".into());
    }
    let file = workspace::regular(path).map_err(|_| INVALID)?;
    let mut meta = None;
    let mut tools = BTreeSet::new();
    for line in BufReader::new(file).lines() {
        let event: Value =
            serde_json::from_str(&line.map_err(|_| INVALID)?).map_err(|_| INVALID)?;
        let p = event.get("payload").ok_or(INVALID)?;
        match event["type"].as_str().ok_or(INVALID)? {
            "session_meta" if meta.is_none() => meta = Some(p.clone()),
            "response_item"
                if matches!(
                    p["type"].as_str(),
                    Some("function_call" | "custom_tool_call")
                ) =>
            {
                let name = p["name"].as_str().ok_or(INVALID)?;
                tools.insert(
                    match name {
                        "exec" | "wait" | "spawn_agent" | "wait_agent" | "list_agents"
                        | "send_message" | "followup_task" | "exec_command" | "write_stdin"
                        | "apply_patch" | "view_image" => name,
                        _ => "other",
                    }
                    .to_owned(),
                );
            }
            "token_usage_record" => {
                let tool = match tools.len() {
                    0 => "no_tool".to_owned(),
                    1 => tools.pop_first().unwrap(),
                    _ => "multiple".to_owned(),
                };
                tools.clear();
                let Some(meta) = &meta else { continue };
                let id = |k: &str| p[k].as_str().filter(|v| !v.is_empty()).ok_or(INVALID);
                let tid = id("thread_id")?;
                if meta["id"] != tid {
                    continue;
                }
                let (rid, sid, turn) = (id("response_id")?, id("session_id")?, id("root_turn_id")?);

                visit(Record {
                    rid,
                    sid,
                    turn,
                    tid,
                    at: parse_time(&event["timestamp"])?,
                    who: actor(meta, p),
                    tool,
                    counters: counts(&p["usage"])?,
                })?;
            }
            _ => (),
        }
    }
    Ok(())
}

pub fn session(req: &Value) -> String {
    // Kimi Code exports the current ACP session to its Bash tool processes.
    if !cfg!(feature = "legacy-compat") && req["host"] == "kimi-code" {
        if let Ok(id) = env::var("KIMI_CODE_SESSION_ID") {
            if !id.is_empty() {
                return id;
            }
        }
    }
    if req["host"] == "codex" {
        env::var("CODEX_THREAD_ID")
            .ok()
            .filter(|v| !v.is_empty())
            .or_else(|| env::var("CODEX_SESSION_ID").ok())
            .unwrap_or_default()
    } else {
        env::var("DELIVER_SESSION_ID").unwrap_or_default()
    }
}

pub fn metered(s: &Value) -> bool {
    ["tokens", "cost_usd"]
        .iter()
        .any(|k| s["config"]["task_budget"].get(*k).is_some())
}

pub fn bind(s: &mut Value, sid: &str) -> Result<()> {
    s["session_id"] = json!(sid);
    if metered(s) && !sid.is_empty() {
        if s.get("budget_sessions").is_none() {
            s["budget_sessions"] = json!([])
        }
        let sessions = s["budget_sessions"].as_array_mut().ok_or(INVALID)?;
        let key = json!(hash(sid));
        if !sessions.contains(&key) {
            sessions.push(key)
        }
    }
    Ok(())
}

fn sample(s: &Value, start: DateTime<Utc>, now: DateTime<Utc>) -> Result<Value> {
    let session = session(s);
    if !session.is_empty() && session != s["session_id"] {
        return Err("resume_required".into());
    }
    let path = workspace::safe(".agents/deliver/budget-usage.json").ok_or(INVALID)?;
    let doc: Value = serde_json::from_slice(&workspace::read_regular(&path).map_err(|_| INVALID)?)
        .map_err(|_| INVALID)?;
    let measured = timestamp(&doc["measured_at"])?;
    let turns = doc["turns"].as_object().ok_or("missing_or_stale_sample")?;
    let rollouts = doc["rollouts"]
        .as_array()
        .ok_or("missing_or_stale_sample")?;
    if doc["flow_id"] != s["flow_id"]
        || !s["session_id"]
            .as_str()
            .is_some_and(|id| !id.is_empty() && turns.contains_key(id))
        || rollouts.is_empty()
        || measured < start
        || measured > now
        || now - measured > chrono::Duration::seconds(300)
    {
        return Err("missing_or_stale_sample".into());
    }
    let sessions = s["budget_sessions"].as_array().ok_or(INVALID)?;
    if sessions
        .iter()
        .any(|id| !turns.keys().any(|sid| hash(sid) == *id))
    {
        return Err("missing_session".into());
    }
    let mut usage = Usage::default();
    for (sid, ids) in turns {
        let ids = ids
            .as_array()
            .filter(|a| !a.is_empty())
            .ok_or("unbound_session")?;
        if !sessions.contains(&json!(hash(sid))) {
            return Err("unbound_session".into());
        }
        for id in ids {
            usage.selected.insert((
                sid.clone(),
                id.as_str()
                    .filter(|v| !v.is_empty())
                    .ok_or("unbound_session")?
                    .into(),
            ));
        }
    }
    for name in rollouts {
        usage.read(
            &path.parent().unwrap().join(name.as_str().ok_or(INVALID)?),
            &doc,
            start,
            now,
        )?;
    }
    if usage.selected != usage.parents {
        return Err("missing_main".into());
    }
    if let Some(old) = s.get("budget_sample") {
        if measured < timestamp(&old["measured_at"])? {
            return Err("stale_sample".into());
        }
        for (key, entry) in old["responses"].as_object().ok_or(INVALID)? {
            let new = usage.seen.get(key).ok_or("usage_regression")?;
            if new["record"] != entry["record"]
                || (!entry["cost"].is_null() && entry["cost"].as_f64() != new["cost"].as_f64())
            {
                return Err("usage_regression".into());
            }
        }
    }
    let cost = usage
        .costs
        .values()
        .sum::<BigDecimal>()
        .to_f64()
        .filter(|v| v.is_finite())
        .ok_or("invalid_cost")?;
    let mut actors = json!({});
    let mut tokens = 0u64;
    for (name, values) in usage.actors {
        tokens = tokens.checked_add(values["total_tokens"]).ok_or(INVALID)?;
        actors[&name] = json!(values);
        actors[&name]["cost_usd"] = if usage.missing.contains(&name) {
            Value::Null
        } else {
            json!(usage.costs[&name].to_f64())
        };
    }
    Ok(
        json!({"responses":usage.seen,"actors":actors,"tokens":tokens,"measured_at":iso(measured),"cost_usd":usage.missing.is_empty().then_some(cost)}),
    )
}

pub fn limits_for(s: &Value) -> Result<serde_json::Map<String, Value>> {
    let mut limits = s["config"]["task_budget"]
        .as_object()
        .ok_or("invalid_task_budget")?
        .clone();
    if let Some(changes) = s["budget_extensions"].as_array() {
        for change in changes {
            limits.extend(
                change["increase_to"]
                    .as_object()
                    .ok_or("invalid_task_budget")?
                    .clone(),
            );
        }
    }
    Ok(limits)
}

pub fn report(s: &Value) -> Result<Value> {
    evaluate(s, &mut None)
}
pub fn evaluate(s: &Value, capture: &mut Option<Value>) -> Result<Value> {
    let limits = limits_for(s)?;
    let now = DateTime::<Utc>::from(SystemTime::now());
    let start = timestamp(&s["journal"][0]["at"])?;
    let terminal = matches!(s["step"].as_str(), Some("done" | "aborted"));
    let end = if terminal {
        timestamp(&s["journal"].as_array().unwrap().last().unwrap()["at"])?
    } else {
        now
    };
    let cycles = |key: &str| s["cycles"][key].as_u64().ok_or(INVALID);
    let review = cycles("spec_review")?
        .checked_add(cycles("code_review")?)
        .ok_or(INVALID)?;
    let mut usage = &s["budget_sample"];
    let mut issue = None;
    let mut unavailable = vec!["cost_usd", "tokens"];
    if unavailable.iter().any(|k| limits.contains_key(*k)) {
        match sample(s, start, now) {
            Ok(value) => {
                if *usage != value {
                    usage = capture.insert(value);
                }
                unavailable.retain(|k| usage[*k].is_null());
            }
            Err(e) => issue = Some(e),
        }
    }
    let used = json!({"seconds":(end-start).num_seconds().max(0),"review_cycles":review,"cost_usd":usage["cost_usd"],"tokens":usage["tokens"]});
    let mut reached = Vec::new();
    for (k, v) in &limits {
        if used.get(k).is_none() || !v.is_number() {
            return Err("invalid_task_budget".into());
        }
        if !used[k].is_null()
            && match (used[k].as_u64(), v.as_u64()) {
                (Some(x), Some(y)) => x >= y,
                _ => used[k].as_f64() >= v.as_f64(),
            }
        {
            reached.push(k);
        }
    }
    let paused = !terminal
        && s["step"] != "blocked"
        && (!reached.is_empty() || unavailable.iter().any(|k| limits.contains_key(*k)));
    Ok(
        json!({"limits":limits,"used":used,"unavailable":unavailable,"reached":reached,"usage_issue":issue,"actors":usage.get("actors").cloned().unwrap_or(json!({})),"measured_at":usage["measured_at"],"paused":paused}),
    )
}
