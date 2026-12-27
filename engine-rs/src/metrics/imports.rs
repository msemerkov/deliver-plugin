//! Merge local annotations, per-action deltas and legacy cumulative counters.
use super::{add, timestamp, Rows, Time, CRITICAL};
use crate::{gate::hash, profile, workspace, Result};
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    io::{BufRead, BufReader},
    path::Path,
};

fn validate(v: &Value) -> Result<()> {
    for (name, value) in v.as_object().ok_or("unknown label")? {
        let k = name.as_str();
        if !CRITICAL.contains(&k)
            && !matches!(
                k,
                "expected_match"
                    | "intervention"
                    | "defects"
                    | "missed"
                    | "clean"
                    | "false_objections"
                    | "manual_interventions"
                    | "tokens"
                    | "cost_usd"
                    | "recoveries"
                    | "attempts"
            )
        {
            return Err("unknown label".into());
        }
        if value.as_f64().is_none_or(|v| v < 0.) {
            return Err("invalid label value".into());
        }
        if k != "cost_usd" && !value.is_u64() {
            return Err("integer count required".into());
        }
        if matches!(k, "expected_match" | "intervention") && value.as_u64().unwrap() > 1 {
            return Err("expected 0 or 1".into());
        }
    }
    for (num, den) in [
        ("recoveries", "attempts"),
        ("missed", "defects"),
        ("false_objections", "clean"),
    ] {
        let (a, b) = (v[num].as_u64(), v[den].as_u64());
        if a.is_some() != b.is_some() || a > b {
            return Err(format!("invalid {num}/{den}"));
        }
    }
    Ok(())
}

pub(super) fn annotate(
    row: &mut Value,
    labels: Option<&Value>,
    usage: Option<&Value>,
) -> Result<()> {
    if let Some(extra) = labels {
        validate(extra)?;
        if let Some(count) = extra["manual_interventions"].as_u64() {
            let flag = u64::from(count > 0);
            if extra.get("intervention").is_some_and(|v| v != flag) {
                return Err("conflicting intervention annotations".into());
            }
            row["intervention"] = json!(flag);
        }
    }
    for items in [labels, usage].into_iter().flatten() {
        for (k, v) in items.as_object().ok_or("invalid usage")? {
            if labels.and_then(|m| m.get(k)).is_some() && usage.and_then(|m| m.get(k)).is_some() {
                return Err("ambiguous usage sources".into());
            }
            row[k] = v.clone();
        }
    }
    Ok(())
}

fn lines(path: &Path) -> Result<impl Iterator<Item = Result<Value>>> {
    let reader = BufReader::new(workspace::regular(path).map_err(|_| "invalid usage file")?);
    Ok(reader.lines().map(|line| {
        profile::strict(&line.map_err(|_| "unreadable event")?).ok_or("invalid usage JSON".into())
    }))
}
fn id<'a>(v: &'a Value, k: &str) -> Result<&'a str> {
    v[k].as_str()
        .filter(|v| !v.is_empty())
        .ok_or("invalid usage identity".into())
}

fn deltas(rows: &Rows, path: &Path) -> Result<Rows> {
    let mut events: BTreeMap<String, BTreeMap<String, (Time, Value)>> = BTreeMap::new();
    for line in lines(path)? {
        let mut item = line?;
        let key = hash(id(&item, "flow_id")?);
        let event = id(&item, "event_id")?.to_owned();
        let at = timestamp(&item["at"])?;
        let err = "unknown flow or invalid usage fields";
        let row = rows.get(&key).ok_or(err)?;
        let obj = item.as_object_mut().ok_or(err)?;
        for k in ["flow_id", "event_id", "at"] {
            obj.remove(k);
        }
        if obj.is_empty() || obj.keys().any(|k| k != "tokens" && k != "cost_usd") {
            return Err(err.into());
        }
        validate(&item)?;
        if at < timestamp(&row["started"])? || at > timestamp(&row["updated"])? {
            return Err("usage outside flow window".into());
        }
        let old = events
            .entry(key)
            .or_default()
            .entry(event)
            .or_insert_with(|| (at, item.clone()));
        if old.0 != at
            || old.1["tokens"] != item["tokens"]
            || old.1["cost_usd"].as_f64() != item["cost_usd"].as_f64()
        {
            return Err("conflicting usage event".into());
        }
    }
    let mut totals = Rows::new();
    for (key, events) in events {
        let mut total = json!({});
        for k in ["tokens", "cost_usd"] {
            if events.values().all(|(_, v)| v.get(k).is_some()) {
                for (_, v) in events.values() {
                    if k == "tokens" {
                        add(&mut total[k], v[k].as_u64().unwrap())?;
                    } else {
                        total[k] =
                            json!(total[k].as_f64().unwrap_or_default() + v[k].as_f64().unwrap());
                    }
                }
            }
        }
        validate(&total)?;
        totals.insert(key, total);
    }
    Ok(totals)
}

fn cumulative(rows: &Rows, path: &Path, out: &mut Rows) -> Result<()> {
    let mut session = None;
    let mut samples = vec![];
    for line in lines(path)? {
        let v = line?;
        let p = &v["payload"];
        match v["type"].as_str() {
            Some("session_meta") => {
                let sid = hash(id(p, "id")?);
                if session.replace(sid.clone()).is_some_and(|s| s != sid) {
                    return Err("multiple Codex sessions".into());
                }
            }
            Some("event_msg") if p["type"] == "token_count" => {
                let tokens = &p["info"]["total_token_usage"]["total_tokens"];
                if !tokens.is_null() {
                    validate(&json!({"tokens":tokens}))?;
                    samples.push((timestamp(&v["timestamp"])?, tokens.as_u64().unwrap()));
                }
            }
            _ => (),
        }
    }
    let mut windows = vec![];
    for (key, r) in rows {
        if session
            .as_ref()
            .is_some_and(|sid| r["session_hash"] == *sid)
        {
            windows.push((timestamp(&r["started"])?, timestamp(&r["updated"])?, key));
        }
    }
    windows.sort();
    if windows.is_empty() || samples.is_empty() {
        return Err("no matching Codex session or counters".into());
    }
    if windows.windows(2).any(|p| p[0].1 > p[1].0) {
        return Err("overlapping Codex flows require explicit usage".into());
    }
    if samples.windows(2).any(|p| p[0].0 > p[1].0) {
        return Err("unordered Codex counters".into());
    }
    for (start, end, key) in windows {
        let left = samples.partition_point(|s| s.0 <= start);
        let right = samples.partition_point(|s| s.0 <= end);
        if left == 0 || left >= right {
            continue;
        }
        let slice = &samples[left - 1..right];
        if slice.windows(2).any(|p| p[0].1 > p[1].1) {
            return Err("Codex counter reset requires explicit usage".into());
        }
        let row = out.entry(key.clone()).or_insert_with(|| json!({}));
        if row.get("tokens").is_some() {
            return Err("ambiguous token sources".into());
        }
        row["tokens"] = json!(slice.last().unwrap().1 - slice[0].1);
    }
    Ok(())
}

pub(super) fn usage(rows: &Rows, path: Option<&Path>, rollout: Option<&Path>) -> Result<Rows> {
    let mut result = path
        .map(|p| deltas(rows, p))
        .transpose()?
        .unwrap_or_default();
    if let Some(file) = rollout {
        cumulative(rows, file, &mut result)?;
    }
    Ok(result)
}
