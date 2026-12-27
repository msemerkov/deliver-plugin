//! Operator decisions bound to an existing flow. Only engine data is written.
use crate::{
    budget,
    canonical::{self, digest},
    config, context, event, gate, guards, guidance, projection,
    state::{self, field},
    storage, view, workspace, Result,
};
use serde_json::{json, Value};
use std::{
    io::{self, IsTerminal, Write},
    path::Path,
    time::SystemTime,
};

const STATE: &str = ".agents/deliver/state.json";

pub fn run(
    args: &[&str],
    shadow: bool,
    compact: bool,
    root: &Path,
    note: &mut Option<Value>,
) -> Result<Value> {
    let extend = args[0] == "extend-budget";
    let (mut flow, mut rev, mut limits) = (None, None, None);
    let mut it = args[1..].iter().copied();
    while let Some(arg) = it.next() {
        let (key, value) = match arg.split_once('=') {
            Some(pair) => pair,
            None => (arg, it.next().ok_or("invalid_argument")?),
        };
        match key {
            "--flow" => flow = Some(value),
            "--rev" => rev = Some(value.parse::<i64>().map_err(|_| "invalid_argument")?),
            "--limits" if extend => limits = Some(value),
            _ => return Err("invalid_argument".into()),
        }
    }
    let flow = flow.ok_or("invalid_argument")?;
    let rev = rev.ok_or("invalid_argument")?;
    if extend {
        return increase(
            flow,
            rev,
            limits.ok_or("invalid_argument")?,
            shadow,
            compact,
            root,
        );
    }
    if shadow {
        return Err("enforce_only".into());
    }
    review(flow, rev, note)
}

fn persist(s: &mut Value, stamp: &str, error: &str) -> Result<()> {
    let shadow = s["mode"] == "shadow";
    let path = Path::new(if shadow {
        ".agents/deliver/shadow.json"
    } else {
        STATE
    });
    state::validate(s)?;
    s["checksum"] = json!(digest(s));
    storage::atomic_checked(path, s, || {
        if digest(&state::load(shadow)?) != stamp {
            return Err(error.into());
        }
        Ok(())
    })?;
    s.as_object_mut().unwrap().remove("checksum");
    Ok(())
}

fn increase(
    flow: &str,
    rev: i64,
    raw: &str,
    shadow: bool,
    compact: bool,
    root: &Path,
) -> Result<Value> {
    let _lock = storage::lock()?;
    let mut s = state::load(shadow)?;
    if s["flow_id"] != flow || s["revision"] != rev {
        return Err("stale_budget_request".into());
    }
    if s["config"].get("task_budget").is_none()
        || matches!(field(&s, "step")?, "done" | "aborted" | "blocked")
    {
        return Err("no_active_budget".into());
    }
    let changes: Value = serde_json::from_str(raw).map_err(|_| "invalid_task_budget")?;
    config::validate_limits(&changes)?;
    let limits = budget::limits_for(&s)?;
    for (name, value) in changes.as_object().unwrap() {
        let old = limits.get(name).ok_or("invalid_budget_increase")?;
        let higher = match (value.as_u64(), old.as_u64()) {
            (Some(a), Some(b)) => a > b,
            _ => value.as_f64().zip(old.as_f64()).is_some_and(|(a, b)| a > b),
        };
        if !higher {
            return Err("invalid_budget_increase".into());
        }
    }
    let stamp = digest(&s);
    event::confirm(
        &s,
        &format!("extend-budget {}", canonical::compact(&changes)),
    )?;
    let at = budget::iso(SystemTime::now().into());
    if s.get("budget_extensions").is_none() {
        s["budget_extensions"] = json!([])
    }
    s["budget_extensions"]
        .as_array_mut()
        .ok_or("invalid_task_budget")?
        .push(json!({
            "revision":rev,"at":at,"increase_to":changes
        }));
    let mut sample = None;
    let status = budget::evaluate(&s, &mut sample)?;
    if let Some(v) = sample {
        s["budget_sample"] = v
    }
    persist(&mut s, &stamp, "stale_budget_request")?;
    view::project(&s, root, compact, Some(status))
}

// An interrupted publish may have staged the *entire* approved snapshot.
fn staged(s: &Value, agent: &Value) -> Result<()> {
    let private = workspace::EXCLUDE;
    if agent["head"] != s["before"]["head"]
        || !gate::git(&["diff", "--no-ext-diff", "--name-only", "-z"])?.is_empty()
        || gate::git(&["ls-files", "--others", "--exclude-standard", "-z"])?
            .split_terminator('\0')
            .any(|p| !private.iter().any(|d| Path::new(p).starts_with(d)))
        || !gate::git(
            &[
                &["diff", "--cached", "--name-only", "-z", "--"][..],
                &private,
            ]
            .concat(),
        )?
        .is_empty()
    {
        return Err("HEAD_or_index_changed".into());
    }
    guards::checked(s, agent)?;
    Ok(())
}

fn capture(s: &Value) -> Result<(Value, String)> {
    let agent = workspace::initial(
        &std::env::current_dir().map_err(|_| "workspace_unavailable")?,
        None,
    )?;
    let step = field(s, "step")?;
    if step == "publish" && agent["index"] != s["before"]["index"] {
        staged(s, &agent)?;
    } else if matches!(
        step,
        "spec_review"
            | "gate_a"
            | "gate_b"
            | "gate_contract"
            | "gate_spike"
            | "green"
            | "review"
            | "publish"
    ) && (s["publication"].is_null() || s["publication"] == json!({}))
    {
        guards::guard(s, &agent, "invalidate")?;
    } else {
        if step == "publish" {
            guards::guard(s, &agent, "read_only")?
        }
        guards::checked(s, &agent)?;
    }
    let binding = workspace::evidence(s, &agent)?;
    let main = workspace::initial(Path::new(field(s, "main")?), None)?;
    Ok((main, digest(&json!([agent, binding]))))
}

fn preview(s: &Value, main: &Value, agent: &str) -> Result<Value> {
    let before = &s["main_before"];
    let mut files = json!({"added":[],"deleted":[],"modified":[]});
    for path in guards::changes(&before["files"], &main["files"])? {
        let kind = if before["files"].get(path).is_none() {
            "added"
        } else if main["files"].get(path).is_none() {
            "deleted"
        } else {
            "modified"
        };
        files[kind].as_array_mut().unwrap().push(json!(path))
    }
    let mut out = json!({"flow_id":s["flow_id"],"revision":s["revision"],"main":s["main"],
        "before":digest(before),"after":digest(main),"agent":agent,"files":files});
    for key in ["head", "index", "branch"] {
        if before[key] != main[key] {
            out[key] = json!({"before":before[key],"after":main[key]})
        }
    }
    Ok(out)
}

fn confirm(preview: &Value) -> Result<&'static str> {
    if !io::stdin().is_terminal() || !io::stderr().is_terminal() {
        return Err("operator_terminal_required".into());
    }
    let code = &digest(preview)[..12];
    let mut safe = preview.clone();
    guidance::clean(&mut safe);
    let mut terminal = io::stderr().lock();
    writeln!(
        terminal,
        "{}\nVerify the main checkout independently. Accept this baseline or keep the flow paused.\nType approve {code} or reject {code}",
        canonical::pretty_ascii(&safe)
    ).map_err(|_|"operator_terminal_required")?;
    let mut line = String::new();
    io::stdin()
        .read_line(&mut line)
        .map_err(|_| "main_confirmation_required")?;
    for decision in ["approve", "reject"] {
        if line.strip_suffix('\n').unwrap_or(&line) == format!("{decision} {code}") {
            return Ok(decision);
        }
    }
    Err("main_confirmation_required".into())
}

fn review(flow: &str, rev: i64, note: &mut Option<Value>) -> Result<Value> {
    let path = Path::new(STATE);
    let (mut s, main, agent) = {
        let _lock = storage::lock()?;
        let mut s = state::load(false)?;
        if s["flow_id"] != flow {
            return Err("invalid_flow_or_event_id".into());
        }
        if s["revision"] != rev {
            return Err("stale_revision".into());
        }
        if s["config"]["main_checkout"] != "interactive" {
            return Err("main_checkout_strict".into());
        }
        if !workspace::interactive(&s) {
            return Err("main_review_unavailable".into());
        }
        context::require_budget(&mut s, path, note)?;
        let (main, agent) = capture(&s)?;
        if main == s["main_before"] {
            return Err("main_checkout_unchanged".into());
        }
        (s, main, agent)
    };
    // Do not hold engine.lock while the operator reviews the two snapshots.
    let preview = preview(&s, &main, &agent)?;
    let decision = confirm(&preview)?;
    let _lock = storage::lock()?;
    if state::load(false)? != s {
        return Err("main_preview_changed".into());
    }
    let (current, binding) = capture(&s)?;
    if current != main || binding != agent {
        return Err("main_preview_changed".into());
    }
    context::require_budget(&mut s, path, note)?;
    let stamp = digest(&s);
    if decision == "approve" {
        s["main_before"] = main
    }
    let row = json!({
        "event_id": storage::uuid4()?, "request": digest(&json!([preview,decision])),
        "type":"main_baseline", "step":s["step"], "next_step":s["step"], "revision":rev+1,
        "source":"operator", "outcome":"accepted", "reason":"ok", "at":projection::now(),
        "evidence":{"decision":decision, "intervention":true, "before":preview["before"],
                    "after":preview["after"], "agent":agent}
    });
    s["journal"].as_array_mut().unwrap().push(row);
    s["revision"] = json!(rev + 1);
    persist(&mut s, &stamp, "main_preview_changed")?;
    projection::project(&s)?;
    Ok(
        json!({"flow_id":flow,"revision":rev+1,"step":s["step"],"decision":decision,"paused":decision=="reject"}),
    )
}
