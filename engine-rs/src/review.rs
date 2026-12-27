//! Consume local reviewer artifacts. Never execute commands in reports.
use crate::{
    analysis, canonical::digest, config, gate, guidance, state::field, storage, view, workspace,
    Result,
};
use bigdecimal::num_bigint::BigUint;
use regex::Regex;
use serde_json::{json, Value};
use std::path::Path;
use std::{collections::BTreeSet, sync::LazyLock, time::SystemTime};

fn strings(v: &Value, key: &str, nonempty: bool) -> bool {
    v.get(key).is_none_or(|a| {
        a.as_array().is_some_and(|a| {
            a.iter()
                .all(|i| i.as_str().is_some_and(|s| !nonempty || !s.is_empty()))
        })
    })
}
pub fn valid(doc: &Value) -> bool {
    schema(doc).is_ok()
}

fn schema(doc: &Value) -> Result<()> {
    if !doc.is_object() {
        return Err("root must be a JSON object".into());
    }
    if !matches!(
        doc["verdict"].as_str(),
        Some("NO_OBJECTIONS" | "OBJECTIONS")
    ) {
        return Err("verdict must be NO_OBJECTIONS or OBJECTIONS".into());
    }
    let issues = doc["issues"].as_array().ok_or("issues must be an array")?;
    for key in ["reviewer", "mode", "diff_base", "created_at"] {
        if doc.get(key).is_some_and(|v| !v.is_string()) {
            return Err(format!("{key} must be a string"));
        }
    }
    for key in ["positive_notes", "merged_from"] {
        if !strings(doc, key, false) {
            return Err(format!("{key} must be an array of strings"));
        }
    }
    if issues.iter().any(|i| {
        ["id", "summary", "source"]
            .iter()
            .any(|k| i[*k].as_str().is_none_or(str::is_empty))
            || ["location", "rule", "fix"]
                .iter()
                .any(|k| !i[*k].is_string())
            || !matches!(
                i["owner"].as_str(),
                Some("tester" | "implementer" | "orchestrator")
            )
            || !matches!(i["severity"].as_str(), Some("BLOCKER" | "MAJOR" | "MINOR"))
    }) {
        return Err("every issue must have id, severity (BLOCKER|MAJOR|MINOR), owner (implementer|tester|orchestrator), location, rule, summary, fix and source".into());
    }
    if issues.iter().any(|i| !strings(i, "sources", true)) {
        return Err("issue.sources must be an array of nonempty strings".into());
    }
    if issues.iter().any(|i| {
        i.get("confidence").is_some()
            && !matches!(i["confidence"].as_str(), Some("CONFIRMED" | "PLAUSIBLE"))
    }) {
        return Err("issue.confidence must be CONFIRMED or PLAUSIBLE".into());
    }
    if issues.iter().any(|i| {
        (i["source"] == "deliver-correctness-reviewer"
            || doc["reviewer"] == "deliver-correctness-reviewer")
            && i.get("confidence").is_none()
    }) {
        return Err(
            "deliver-correctness-reviewer issues must include confidence (CONFIRMED or PLAUSIBLE)"
                .into(),
        );
    }
    if issues
        .iter()
        .any(|i| i["severity"] != "MINOR" && i["confidence"] == "PLAUSIBLE")
    {
        return Err("PLAUSIBLE issues must be capped at MINOR severity".into());
    }
    let objections = issues.iter().any(|i| i["severity"] != "MINOR");
    if objections && doc["verdict"] == "NO_OBJECTIONS" {
        return Err("verdict NO_OBJECTIONS cannot contain BLOCKER or MAJOR issues".into());
    }
    if !objections && doc["verdict"] == "OBJECTIONS" {
        return Err("verdict OBJECTIONS requires at least one BLOCKER or MAJOR issue".into());
    }
    Ok(())
}

pub fn read_report(file: &std::path::Path) -> Result<Value> {
    let name = file.display();
    let raw =
        workspace::read_pinned(file).map_err(|_| format!("Missing review report file: {name}."))?;
    let doc = std::str::from_utf8(&raw)
        .ok()
        .and_then(crate::profile::strict)
        .ok_or_else(|| {
            format!(
                "Review report {name} is not valid JSON: expected one unambiguous UTF-8 document"
            )
        })?;
    schema(&doc).map_err(|why| format!("Review report {name} failed schema validation: {why}"))?;
    Ok(doc)
}

// Python's int() accepts the Unicode decimal digits matched by \d.
// Each contiguous run consists of one or more ordered 0..9 sets.
fn line_number(raw: &str) -> Option<BigUint> {
    static DIGIT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^\d$").unwrap());
    if raw.is_ascii() {
        return raw.parse().ok();
    }
    let digits: Vec<_> = raw
        .chars()
        .map(|c| {
            if c.is_ascii_digit() {
                return c as u8 - b'0';
            }
            let mut start = c as u32;
            while char::from_u32(start - 1)
                .is_some_and(|p| DIGIT.is_match(p.encode_utf8(&mut [0; 4])))
            {
                start -= 1;
            }
            ((c as u32 - start) % 10) as u8
        })
        .collect();
    BigUint::from_radix_be(&digits, 10)
}

fn location(v: &Value) -> (&str, Option<BigUint>, &str) {
    static LOC: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^(.*?):(\d+)(?::\d+|-\d+(?::\d+)?)?$").unwrap());
    let path = v["location"]
        .as_str()
        .unwrap()
        .trim()
        .trim_start_matches("./");
    if let Some(c) = LOC.captures(path) {
        (c.get(1).unwrap().as_str(), line_number(&c[2]), path)
    } else {
        (path, None, path)
    }
}
fn tokens(v: &Value) -> Vec<String> {
    static TOKEN: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"[\p{L}\p{N}_]+|[^\p{L}\p{N}_\s]").unwrap());
    // Python re tokenizes after str.casefold(). Store only exceptions to
    // single-character lowercase, generated from Python Unicode 15.1.0.
    static FOLD: LazyLock<std::collections::BTreeMap<char, String>> =
        LazyLock::new(|| serde_json::from_str(include_str!("casefold.json")).unwrap());
    let mut text = String::new();
    for c in v["summary"]
        .as_str()
        .unwrap()
        .trim()
        .trim_end_matches('.')
        .chars()
    {
        if let Some(fold) = FOLD.get(&c) {
            text.push_str(fold);
        } else {
            text.extend(c.to_lowercase());
        }
    }
    TOKEN
        .find_iter(&text)
        .map(|m| m.as_str().to_string())
        .collect()
}
fn duplicate(a: &Value, b: &Value) -> bool {
    let (p, i, x) = location(a);
    let (q, j, y) = location(b);
    let suffix = |a: &str, b: &str| {
        a.starts_with('/') && !b.starts_with('/') && a.ends_with(&format!("/{b}"))
    };
    if p.is_empty()
        || q.is_empty()
        || !(p == q || suffix(p, q) || suffix(q, p))
        || a["owner"] != b["owner"]
        || (x != y
            && i.zip(j)
                .is_none_or(|(i, j)| (if i > j { i - j } else { j - i }) > BigUint::from(3u8)))
    {
        return false;
    }
    let (mut short, mut long) = (tokens(a), tokens(b));
    if short.len() > long.len() {
        std::mem::swap(&mut short, &mut long)
    }
    let words = short
        .iter()
        .filter(|s| s.chars().all(char::is_alphanumeric))
        .count();
    words > 0
        && (short == long
            || words >= 4
                && long.len() == short.len() + 1
                && long.starts_with(&short)
                && long.last().unwrap().chars().all(char::is_alphabetic))
}
fn combine(a: &mut Value, b: Value) {
    let priority = |v: &Value| {
        (
            match v["severity"].as_str() {
                Some("BLOCKER") => 3,
                Some("MAJOR") => 2,
                _ => 1,
            },
            match v["confidence"].as_str() {
                Some("CONFIRMED") => 2,
                Some("PLAUSIBLE") => 1,
                _ => 0,
            },
        )
    };
    let mut sources = Vec::new();
    for source in a["sources"]
        .as_array()
        .unwrap()
        .iter()
        .chain(b["sources"].as_array().unwrap())
    {
        let name = source.as_str().unwrap().to_owned();
        if !sources.contains(&name) {
            sources.push(name)
        }
    }
    let other = if priority(a) < priority(&b) {
        std::mem::replace(a, b)
    } else {
        b
    };
    if a["fix"] == "" {
        a["fix"] = other["fix"].clone()
    }
    a["source"] = json!(sources.join("+"));
    a["sources"] = json!(sources);
}
pub fn stamp() -> String {
    chrono::DateTime::<chrono::Utc>::from(SystemTime::now())
        .to_rfc3339_opts(chrono::SecondsFormat::Secs, true)
}
// Merge the exact validated documents, including in the engine path where
// the reports have already been checked against the current revision.
fn merge<'a>(reports: impl IntoIterator<Item = (&'a str, Value)>) -> Result<Value> {
    let mut reviewers = Vec::new();
    let mut base: Option<(&str, String)> = None;
    let mut issues = Vec::<Value>::new();
    let mut notes = Vec::new();
    for (name, doc) in reports {
        let reviewer = doc["reviewer"]
            .as_str()
            .filter(|v| !v.is_empty())
            .unwrap_or(name);
        if !reviewers.iter().any(|r| r == reviewer) {
            reviewers.push(reviewer.to_owned());
        }
        if let Some(value) = doc["diff_base"].as_str() {
            if let Some((first, expected)) = &base {
                if value != expected {
                    return Err(format!(
                        "Conflicting diff_base: {first} ({}) and {name} ({})",
                        repr(expected),
                        repr(value)
                    ));
                }
            } else {
                base = Some((name, value.to_owned()));
            }
        }
        for note in doc["positive_notes"].as_array().into_iter().flatten() {
            if note != "" && !notes.contains(note) {
                notes.push(note.clone())
            }
        }
        for issue in doc["issues"].as_array().unwrap() {
            let mut item = issue.clone();
            if item["sources"].as_array().is_none_or(Vec::is_empty) {
                item["sources"] = json!([item["source"]])
            }
            if let Some(other) = issues.iter_mut().find(|i| duplicate(i, &item)) {
                combine(other, item)
            } else {
                issues.push(item)
            }
        }
    }
    let verdict = if issues.iter().any(|i| i["severity"] != "MINOR") {
        "OBJECTIONS"
    } else {
        "NO_OBJECTIONS"
    };
    if reviewers.is_empty() {
        return Err("missing_review_reports".into());
    }
    let mut merged = json!({"reviewer":"deliver-merged-review","created_at":stamp(),"verdict":verdict,
        "merged_from":reviewers,"issues":issues,"positive_notes":notes});
    if let Some((_, value)) = base {
        merged["diff_base"] = json!(value);
    }
    if !valid(&merged) {
        return Err("invalid_merged_report".into());
    }
    Ok(merged)
}

fn repr(s: &str) -> String {
    let quote = if s.contains('\'') && !s.contains('"') {
        '"'
    } else {
        '\''
    };
    let text = s
        .replace('\\', "\\\\")
        .replace(quote, &format!("\\{quote}"))
        .replace('\n', "\\n")
        .replace('\t', "\\t")
        .replace('\r', "\\r");
    format!("{quote}{text}{quote}")
}

pub fn merge_cli(args: &[String]) -> Result<()> {
    if args.len() < 2 {
        return Err(usage!(
            "merge-review-reports",
            "<output.json> <in1.json> [<in2.json> ...]"
        )
        .into());
    }
    let reports = args[1..]
        .iter()
        .map(|name| Ok((name.as_str(), read_report(Path::new(name))?)))
        .collect::<Result<Vec<_>>>()?;
    let merged = merge(reports)?;
    let path = Path::new(".").join(&args[0]);
    if path.ancestors().any(|part| {
        part.is_symlink()
            && !(cfg!(target_os = "macos") && matches!(part.to_str(), Some("/tmp" | "/var")))
    }) {
        return Err("unsafe_report_path".into());
    }
    let parent = path.parent().ok_or("unsafe_report_path")?;
    std::fs::create_dir_all(parent).map_err(|e| e.to_string())?;
    storage::atomic_pretty(&path, &merged)
}

pub fn collect(s: &Value, e: &mut Value) -> Result<()> {
    let step = field(s, "step")?;
    let roles = view::reviewers(step, s["class"] == "major");
    let mut artifacts = json!({});
    let mut docs = vec![];
    let mut notes = vec![];
    let flow = field(s, "flow_id")?;
    if flow.is_empty()
        || !flow
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
    {
        return Err("invalid_flow_id".into());
    }
    for role in &roles {
        let name = format!(
            ".agents/deliver/reports/{flow}-{}-{role}.json",
            s["revision"]
        );
        let file = workspace::safe_relative(&name)?;
        if *role == crate::lint::ROLE {
            let lint = crate::lint::reports(s, &file)?;
            for (i, doc) in lint.iter().enumerate() {
                let path = if i == 0 {
                    file.clone()
                } else {
                    file.with_extension(format!("{i}.json"))
                };
                artifacts[path.to_str().ok_or("invalid_report_path")?] = json!(digest(doc));
            }
            docs.extend(lint);
            continue;
        }
        let doc = read_report(&file).map_err(|_| format!("missing_or_invalid_report:{name}"))?;
        if doc["reviewer"] != *role
            || ["diff_base", "snapshot", "revision", "flow_id", "spec_hash"]
                .iter()
                .any(|k| doc[*k] != s[*k])
        {
            return Err(format!("stale_report:{name}"));
        }
        if !strings(&doc, "deviations", false) {
            return Err("invalid_review_deviations".into());
        }
        if let Some(list) = doc["deviations"].as_array() {
            notes.extend_from_slice(list)
        }
        artifacts[&name] = json!(digest(&doc));
        docs.push(doc);
    }
    if step == "review" && docs.len() > 1 {
        let merged = merge(roles.iter().copied().zip(docs))?;
        let file = workspace::safe_relative(&format!(
            ".agents/deliver/reports/merged-{}.json",
            s["revision"]
        ))?;
        storage::atomic(&file, &merged)?;
        artifacts[file.to_str().ok_or("invalid_report_path")?] = json!(digest(&merged));
        docs = vec![merged];
    }
    let issues: Vec<_> = docs
        .iter()
        .flat_map(|doc| doc["issues"].as_array().unwrap())
        .collect();
    let owners = issues
        .iter()
        .filter(|i| i["severity"] != "MINOR")
        .map(|i| i["owner"].as_str().unwrap())
        .collect::<BTreeSet<_>>();
    if s.get("claim").is_some() {
        e["report_artifacts"] = artifacts;
    }
    e["reviewers"] = json!(roles);
    e["owners"] = json!(owners);
    e["reports_hash"] = json!(digest(&json!(&docs)));
    e["issues"] = Value::Array(
        issues
            .iter()
            .map(|i| {
                view::select(
                    i,
                    "id severity owner location rule summary fix source sources confidence",
                )
            })
            .collect(),
    );
    e["deviations"] = Value::Array(notes);
    guidance::clean(&mut e["issues"]);
    guidance::clean(&mut e["deviations"]);
    e["verdict"] = json!(if owners.is_empty() {
        "NO_OBJECTIONS"
    } else {
        "OBJECTIONS"
    });
    Ok(())
}
pub fn seal(s: &mut Value, e: &mut Value) -> Result<()> {
    if s["config"]["auto_labels"] == true {
        let analysis = analysis::analyze(s)?;
        let labels = s["explicit_labels"]
            .as_array()
            .ok_or("invalid_labels")?
            .iter()
            .chain(analysis["recommended_labels"].as_array().unwrap())
            .filter_map(Value::as_str)
            .collect::<BTreeSet<_>>();
        s["config"]["labels"] = json!(labels);
        config::validate(&s["config"])?;
    }
    let green = s["journal"]
        .as_array()
        .unwrap()
        .iter()
        .rev()
        .find(|row| row["type"] != "main_baseline")
        .ok_or("missing_green")?;
    e["changed_files"] = gate::files(s)?;
    e["green_hash"] = json!(digest(green.get("evidence").ok_or("missing_green")?));
    e["plan_hash"] = json!(digest(&gate::sealed_plan(s)?));
    e["review_hash"] = json!(digest(&view::select(
        e,
        "reviewers reports_hash verdict issues deviations"
    )));
    Ok(())
}
