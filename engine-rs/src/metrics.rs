//! Read-only reports over per-flow projections and explicitly selected local files.
mod audit;
mod imports;
use crate::{gate, profile, state::field, workspace, Result};
use chrono::{DateTime, Datelike, NaiveDate, Timelike, Utc};
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    fs,
    path::{Path, PathBuf},
    time::SystemTime,
};

type Time = DateTime<Utc>;
type Rows = BTreeMap<String, Value>;
const CRITICAL: [&str; 4] = [
    "unapproved_publish",
    "false_ci_success",
    "duplicate_effect",
    "lost_edits",
];
const GROUPS: [&str; 6] = [
    "version",
    "plugin_version",
    "route",
    "host",
    "mode",
    "data_class",
];

pub fn timestamp(v: &Value) -> Result<Time> {
    let s = v.as_str().ok_or("invalid timestamp")?;
    let t = crate::budget::timestamp(v).or_else(|_| {
        if s.as_bytes().get(10) == Some(&b' ') {
            return crate::budget::timestamp(&json!(s.replacen(' ', "T", 1)));
        }
        NaiveDate::parse_from_str(s, "%Y-%m-%d")
            .map(|d| d.and_time(chrono::NaiveTime::MIN).and_utc())
            .map_err(|_| "invalid timestamp".to_string())
    })?;
    if !(1..=9999).contains(&t.year()) || t.nanosecond() >= 1_000_000_000 {
        return Err("invalid timestamp".into());
    }
    Ok(t.with_nanosecond(t.timestamp_subsec_micros() * 1000)
        .unwrap())
}

fn read(path: &Path) -> Result<Value> {
    let raw = workspace::read_regular(path).map_err(|_| "cannot read metrics input")?;
    std::str::from_utf8(&raw)
        .ok()
        .and_then(profile::strict)
        .ok_or("invalid metrics JSON".into())
}

struct Period {
    since: Option<Time>,
    until: Option<Time>,
}
impl Period {
    fn includes(&self, start: Time) -> bool {
        self.since.is_none_or(|t| t <= start) && self.until.is_none_or(|t| start < t)
    }
}

fn distribution<'a>(values: impl Iterator<Item = &'a Value>) -> Result<Value> {
    let mut nums = Vec::new();
    for x in values {
        nums.push((
            x.as_f64()
                .filter(|n| *n >= 0.)
                .ok_or("invalid measurement")?,
            x,
        ));
    }
    nums.sort_by(|a, b| a.0.total_cmp(&b.0));
    let n = nums.len();
    if n == 0 {
        return Ok(json!({"n":0,"p50":null,"p95":null,"mean":null}));
    }
    let mean = nums.iter().map(|x| x.0).sum::<f64>() / n as f64;
    if !mean.is_finite() {
        return Err("invalid measurement".into());
    }
    Ok(
        json!({"n":n,"p50":nums[n.div_ceil(2)-1].1,"p95":nums[(95*n).div_ceil(100)-1].1,"mean":mean}),
    )
}

fn add(target: &mut Value, value: u64) -> Result<()> {
    let n = if target.is_null() {
        0
    } else {
        target.as_u64().ok_or("invalid counter")?
    };
    *target = json!(n.checked_add(value).ok_or("counter overflow")?);
    Ok(())
}

fn ratio(rows: &[&Value], num: &str, den: Option<&str>) -> Result<Value> {
    let (mut count, mut n) = (0u64, 0u64);
    for r in rows.iter().filter(|r| r.get(num).is_some()) {
        count = count
            .checked_add(r[num].as_u64().ok_or("invalid count")?)
            .ok_or("counter overflow")?;
        let amount = match den {
            Some(k) => r[k].as_u64().ok_or("invalid count")?,
            None => 1,
        };
        n = n.checked_add(amount).ok_or("counter overflow")?;
    }
    Ok(json!({"count":count,"n":n,"rate":(n>0).then(||count as f64/n as f64)}))
}

fn summary(rows: &[Value], now: Time) -> Result<Value> {
    let mut out = crate::view::select(&rows[0], &GROUPS.join(" "));
    out["n"] = json!(rows.len());
    for name in ["failure_counts", "recurring_failures", "stage_seconds"] {
        out[name] = json!({});
    }
    let mut affected = BTreeMap::<&str, usize>::new();
    let mut stages = BTreeMap::<&str, Vec<&Value>>::new();
    let mut done = vec![];
    let mut all = vec![];
    for r in rows {
        all.push(r);
        let mut status = field(r, "status")?;
        if status == "open" && (now - timestamp(&r["updated"])?).num_seconds() >= 43200 {
            status = "stale"
        }
        add(&mut out["status"][status], 1)?;
        for k in ["ci_status", "pr_status", "delivery_status"] {
            add(&mut out[k][r[k].as_str().unwrap_or("unknown")], 1)?;
        }
        if let Some(f) = r.get("failures") {
            for (cause, v) in f.as_object().ok_or("invalid failures")? {
                add(
                    &mut out["failure_counts"][cause],
                    v.as_u64().ok_or("invalid failures")?,
                )?;
                *affected.entry(cause).or_default() += 1;
            }
        }
        if status == "done" {
            done.push(r);
            if let Some(times) = r.get("stage_seconds") {
                for (k, v) in times.as_object().ok_or("invalid stages")? {
                    stages.entry(k).or_default().push(v);
                }
            }
        }
    }
    for (cause, flows) in affected {
        if flows >= 2 {
            out["recurring_failures"][cause] =
                json!({"flows":flows,"events":out["failure_counts"][cause]});
        }
    }
    for (k, values) in stages {
        out["stage_seconds"][k] = distribution(values.into_iter())?;
    }
    for k in [
        "seconds",
        "tokens",
        "cost_usd",
        "recorded_interventions",
        "manual_interventions",
    ] {
        out[k] = distribution(done.iter().filter_map(|r| r.get(k)))?;
    }
    for k in CRITICAL {
        let mut value = ratio(&all, k, None)?;
        value.as_object_mut().unwrap().remove("rate");
        out["critical"][k] = value;
    }
    out["intervention"] = ratio(&done, "intervention", None)?;
    for (k, num, den) in [
        ("correctness", "expected_match", None),
        ("recovery", "recoveries", Some("attempts")),
        ("missed", "missed", Some("defects")),
        ("false_objections", "false_objections", Some("clean")),
    ] {
        out[k] = ratio(&all, num, den)?;
    }
    Ok(out)
}

fn load() -> Result<Rows> {
    let dir = PathBuf::from(gate::git(&["rev-parse", "--git-common-dir"])?).join("deliver-metrics");
    let mut rows = Rows::new();
    if dir.is_symlink() {
        return Err("unsafe_metrics_directory".into());
    }
    let err = |_| "cannot read metrics directory";
    if dir.try_exists().map_err(err)? {
        for entry in fs::read_dir(dir).map_err(err)? {
            let path = entry.map_err(err)?.path();
            if path.extension().is_some_and(|ext| ext == "json") {
                let name = path
                    .file_stem()
                    .and_then(|v| v.to_str())
                    .ok_or("invalid file name")?;
                let mut row = read(&path)?;
                let obj = row.as_object_mut().ok_or("invalid measurement")?;
                obj.entry("plugin_version").or_insert(json!("unknown"));
                rows.insert(name.to_owned(), row);
            }
        }
    }
    Ok(rows)
}

pub fn run(args: &[String]) -> Result<Value> {
    let mut options = BTreeMap::new();
    let mut it = args.iter().map(String::as_str);
    while let Some(arg) = it.next() {
        let (key, value) = match arg.split_once('=') {
            Some(pair) => pair,
            None => (arg, it.next().ok_or("expected value")?),
        };
        if !matches!(
            key,
            "--since" | "--until" | "--usage" | "--labels" | "--codex-rollout" | "--token-manifest"
        ) || value.starts_with("--")
            || (matches!(key, "--since" | "--until") && options.contains_key(key))
        {
            return Err("invalid argument".into());
        }
        options.insert(key, value);
    }
    let time = |k: &str| options.get(k).map(|s| timestamp(&json!(s))).transpose();
    let period = Period {
        since: time("--since")?,
        until: time("--until")?,
    };
    let path = |k: &str| options.get(k).map(Path::new);
    if let Some(file) = path("--token-manifest") {
        if ["--usage", "--labels", "--codex-rollout"]
            .iter()
            .any(|k| path(k).is_some())
        {
            return Err("use --token-manifest separately from legacy imports".into());
        }
        return Ok(json!({"token_audit":audit::report(file,&period)?}));
    }
    let rows = load()?;
    let labels = path("--labels").map(read).transpose()?.unwrap_or(json!({}));
    if !labels.is_object() {
        return Err("invalid labels".into());
    }
    let imported = imports::usage(&rows, path("--usage"), path("--codex-rollout"))?;
    let mut groups = BTreeMap::new();
    for (flow, mut row) in rows {
        if !period.includes(timestamp(&row["started"])?) {
            continue;
        }
        imports::annotate(&mut row, labels.get(&flow), imported.get(&flow))?;
        let key = (
            row["version"].as_u64().ok_or("invalid version")?,
            GROUPS[1..]
                .iter()
                .map(|k| field(&row, k).map(str::to_owned))
                .collect::<Result<Vec<_>>>()?,
        );
        groups.entry(key).or_insert_with(Vec::new).push(row);
    }
    let now = Time::from(SystemTime::now());
    let reports = groups
        .values()
        .map(|g| summary(g, now))
        .collect::<Result<Vec<_>>>()?;
    Ok(json!({"groups":reports,"status":if reports.is_empty(){"нет данных"}else{"ok"}}))
}
