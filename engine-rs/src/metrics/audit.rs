//! Audit only the states and rollouts named in the manifest, without Git or network access.
use super::{add, distribution, read, timestamp, Period, Time};
use crate::{budget, gate::hash, projection, state::field, view, Result};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
};

const COHORT: &str = "host mode data_class route status class spec_order";

struct Window {
    session: String,
    start: Time,
    end: Time,
    events: Vec<(Time, String)>,
    row: Value,
}

fn windows(dir: &Path, states: &[Value]) -> Result<Vec<Window>> {
    let mut list = Vec::<Window>::new();
    let mut seen = BTreeSet::new();
    for path in states {
        let s = read(&dir.join(path.as_str().ok_or("invalid state path")?))?;
        let data = projection::metrics(&s)?;
        let session = data["session_hash"]
            .as_str()
            .ok_or("need a single bound Codex session per flow")?
            .to_owned();
        let fid = hash(field(&s, "flow_id")?);
        if !seen.insert(fid.clone()) {
            return Err("duplicate flow".into());
        }
        let mut row = view::select(&data, COHORT);
        row["flow_hash"] = json!(fid);
        row["plugin_version"] = data["plugin_version"].clone();
        for (k, allowed) in [
            ("class", &["patch", "minor", "major"][..]),
            ("spec_order", &["code-first", "tests-first"][..]),
        ] {
            row[k] = json!(field(&s, k)
                .ok()
                .filter(|v| allowed.contains(v))
                .unwrap_or("unknown"));
        }
        let start = timestamp(&data["started"])?;
        let end = timestamp(&data["updated"])?;
        let mut events = vec![];
        for e in s["journal"].as_array().ok_or("invalid journal")? {
            events.push((
                timestamp(&e["at"])?,
                projection::stage(field(e, "next_step")?).to_owned(),
            ));
        }
        if start > end || events.windows(2).any(|p| p[0].0 > p[1].0) {
            return Err("invalid journal chronology".into());
        }
        if list
            .iter()
            .any(|w| w.session == session && start <= w.end && w.start <= end)
        {
            return Err("overlapping flow windows".into());
        }
        list.push(Window {
            session,
            start,
            end,
            events,
            row,
        });
    }
    Ok(list)
}

#[derive(PartialEq)]
struct Sample {
    at: Time,
    turn: (String, String),
    thread: String,
    who: String,
    tool: String,
    counts: Value,
}

fn merge(target: &mut Value, counts: &Value) -> Result<()> {
    for (name, v) in counts.as_object().ok_or("invalid counters")? {
        add(&mut target[name], v.as_u64().ok_or("invalid counters")?)?;
    }
    Ok(())
}

pub(super) fn report(file: &Path, period: &Period) -> Result<Value> {
    let dir = file.parent().ok_or("invalid manifest path")?;
    let spec = read(file)?;
    let paths = |k: &str| {
        spec[k]
            .as_array()
            .filter(|a| !a.is_empty())
            .ok_or("empty token manifest")
    };
    let rollouts = paths("rollouts")?;
    let flows = windows(dir, paths("states")?)?;
    let mut unique = BTreeMap::new();
    let mut parents = BTreeSet::new();
    for name in rollouts {
        budget::records(
            &dir.join(name.as_str().ok_or("invalid rollout path")?),
            timestamp,
            |r| {
                let turn = (hash(r.sid), hash(r.turn));
                if r.who == "main" && r.tid == r.sid {
                    parents.insert(turn.clone());
                }
                let sample = Sample {
                    at: r.at,
                    turn,
                    thread: hash(r.tid),
                    who: r.who,
                    tool: r.tool,
                    counts: r.counters,
                };
                let key = hash(r.rid);
                if let Some(old) = unique.get(&key) {
                    if old != &sample {
                        return Err("conflicting response_id".into());
                    }
                } else {
                    unique.insert(key, sample);
                }
                Ok(())
            },
        )
        .map_err(|why| {
            if why == "usage_unavailable" {
                "invalid token counters".to_owned()
            } else {
                why
            }
        })?;
    }
    let mut out = json!({"totals":{},"roles":{},"actors":{}});
    let mut selected = vec![];
    for Window {
        session,
        start,
        end,
        events,
        mut row,
    } in flows
    {
        if !period.includes(start) {
            continue;
        }
        for r in unique.values() {
            if r.turn.0 != session || r.at < start || r.at > end {
                continue;
            }
            if !parents.contains(&r.turn) || (r.who == "main" && r.thread != session) {
                return Err("unbound Codex usage".into());
            }
            let index = events.partition_point(|(at, _)| *at <= r.at);
            let stage = &events[index.checked_sub(1).ok_or("invalid journal chronology")?].1;
            let actor = match r.who.as_str() {
                a @ ("main" | "auto_review") => a,
                _ => "subagents",
            };
            merge(&mut row["stages"][stage], &r.counts)?;
            merge(&mut row["roles"][&r.who], &r.counts)?;
            merge(&mut row["tools"][&r.tool], &r.counts)?;
            merge(&mut row["totals"], &r.counts)?;
            merge(&mut out["actors"][actor], &r.counts)?;
            merge(&mut out["roles"][&r.who], &r.counts)?;
            merge(&mut out["totals"], &r.counts)?;
        }
        if row["roles"].get("main").is_none() {
            return Err("no main token_usage_record for a selected flow".into());
        }
        selected.push(row);
    }
    out["versions"] = versions(&selected)?;
    out["flows"] = Value::Array(selected);
    Ok(out)
}

fn versions(flows: &[Value]) -> Result<Value> {
    let mut buckets = BTreeMap::<Vec<&str>, BTreeMap<&str, Vec<&Value>>>::new();
    for f in flows {
        let cohort = COHORT
            .split_whitespace()
            .map(|k| field(f, k))
            .collect::<Result<Vec<_>>>()?;
        buckets
            .entry(cohort)
            .or_default()
            .entry(field(f, "plugin_version")?)
            .or_default()
            .push(f);
    }
    let mut out = vec![];
    for group in buckets.into_values() {
        let mut versions: Vec<_> = group.into_iter().collect();
        versions.sort_by_cached_key(|(v, _)| {
            v.split('.')
                .filter_map(|s| s.parse::<bigdecimal::num_bigint::BigUint>().ok())
                .collect::<Vec<_>>()
        });
        let mut prior: Option<Value> = None;
        for (version, subset) in versions {
            let mut row = view::select(subset[0], COHORT);
            row["plugin_version"] = json!(version);
            row["n"] = json!(subset.len());
            for k in subset[0]["totals"].as_object().unwrap().keys() {
                row[k] = distribution(subset.iter().map(|r| &r["totals"][k]))?;
                if let Some(previous) = prior.as_ref() {
                    row["baseline"] = previous["plugin_version"].clone();
                    let base = previous[k]["mean"].as_f64().unwrap();
                    let mean = row[k]["mean"].as_f64().unwrap();
                    row["mean_change_percent"][k] = if base == 0. {
                        Value::Null
                    } else {
                        json!(format!("{:.2}", 100. * (mean / base - 1.))
                            .parse::<f64>()
                            .unwrap())
                    };
                }
            }
            if version != "unknown" {
                prior = Some(row.clone());
            }
            out.push(row);
        }
    }
    Ok(Value::Array(out))
}
