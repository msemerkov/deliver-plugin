use crate::{profile, Result};
use regex::Regex;
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};

const SIGNALS: &[(&str, &[&str])] = &[
    (
        "auth",
        &[
            "auth",
            "authn",
            "authz",
            "authentication",
            "authorization",
            "oauth",
            "permissions",
        ],
    ),
    (
        "payments",
        &[
            "payment", "payments", "billing", "checkout", "refund", "refunds",
        ],
    ),
    (
        "migration",
        &["migration", "migrations", "alembic", "flyway"],
    ),
    (
        "public-api",
        &["api", "openapi", "swagger", "graphql", "proto", "protobuf"],
    ),
    (
        "infrastructure",
        &[
            "infrastructure",
            "infra",
            "terraform",
            "tf",
            "k8s",
            "helm",
            "dockerfile",
            "docker",
            "kubernetes",
            "jenkinsfile",
        ],
    ),
];

pub fn signals(path: &str) -> BTreeSet<&'static str> {
    let lower = path.to_lowercase();
    let mut hits = BTreeSet::new();
    for word in lower.split(|c: char| !c.is_ascii_alphanumeric()) {
        for &(name, words) in SIGNALS {
            if words.contains(&word) {
                hits.insert(name);
            }
        }
    }
    if [".github/workflows/", ".gitlab-ci.", ".circleci/"]
        .iter()
        .any(|prefix| lower.starts_with(prefix))
    {
        hits.insert("infrastructure");
    }
    hits
}

// Like fnmatchcase, '*' and '?' also match directory separators.
pub fn pattern(raw: &str) -> Result<Regex> {
    let mut source = String::from("(?s)^");
    let mut chars = raw.chars().peekable();
    while let Some(c) = chars.next() {
        match c {
            '*' => {
                while chars.peek() == Some(&'*') {
                    chars.next();
                }
                source.push_str(".*");
            }
            '?' => source.push('.'),
            '[' => {
                let mut probe = chars.clone();
                let negated = probe.next_if_eq(&'!').is_some();
                let mut items = Vec::new();
                if probe.next_if_eq(&']').is_some() {
                    items.push(']');
                }
                while probe.peek().is_some_and(|c| *c != ']') {
                    items.push(probe.next().unwrap());
                }
                if probe.next().is_none() {
                    source.push_str(r"\[");
                    continue;
                }
                chars = probe;
                source.push('[');
                if negated {
                    source.push('^');
                }
                for (i, c) in items.iter().enumerate() {
                    if *c == '-' && i != 0 && i + 1 != items.len() {
                        source.push('-');
                    } else {
                        source.push_str(&regex::escape(&c.to_string()));
                    }
                }
                source.push(']');
            }
            _ => source.push_str(&regex::escape(&c.to_string())),
        }
    }
    source.push('$');
    Regex::new(&source).map_err(|_| "invalid_profile".into())
}

fn documentation(path: &str) -> bool {
    let Some((stem, ext)) = path.rsplit('/').next().unwrap().rsplit_once('.') else {
        return false;
    };
    !stem.is_empty()
        && matches!(ext.to_lowercase().as_str(), "md" | "rst" | "txt")
        && (path.starts_with("docs/")
            || matches!(
                stem.to_uppercase().as_str(),
                "README" | "CHANGELOG" | "CONTRIBUTING"
            ))
}

pub fn recommend(args: &[&str]) -> Result<Value> {
    let mut args = args.iter().copied().peekable();
    let (mut route, mut class, mut coverage, mut requirements) = ("", "", "unknown", "unknown");
    let mut paths = BTreeSet::new();
    let mut risks = BTreeSet::new();
    let mut lines = None;
    while let Some(arg) = args.next() {
        let (key, inline) = arg
            .split_once('=')
            .map_or((arg, None), |(key, v)| (key, Some(v)));
        if key == "--paths" {
            paths.clear();
            if let Some(p) = inline {
                paths.insert(p);
            } else {
                while let Some(p) = args.next_if(|p| !p.starts_with("--")) {
                    paths.insert(p);
                }
            }
            if paths.is_empty() {
                return Err("invalid_argument".into());
            }
            continue;
        }
        let value = inline.or_else(|| args.next()).ok_or("invalid_argument")?;
        match key {
            "--route" => route = value,
            "--class" => class = value,
            "--lines" => lines = Some(value.parse::<i64>().map_err(|_| "invalid_argument")?),
            "--coverage" if matches!(value, "adequate" | "weak" | "n/a" | "unknown") => {
                coverage = value
            }
            "--requirements"
                if matches!(value, "clear" | "unclear" | "exploratory" | "unknown") =>
            {
                requirements = value
            }
            "--risk"
                if matches!(value, "new-boundary" | "none")
                    || SIGNALS.iter().any(|(name, _)| *name == value) =>
            {
                risks.insert(value);
            }
            _ => return Err("invalid_argument".into()),
        }
    }
    if !matches!(
        (route, class),
        ("light", "patch")
            | ("spec" | "prototype-first", "minor" | "major")
            | ("contract-first", "major")
    ) {
        return Err("invalid_class".into());
    }
    if !paths.iter().all(|p| profile::relative(p)) {
        return Err("invalid_scope_path".into());
    }
    if lines.is_some_and(|n| n < 0) || (risks.contains("none") && risks.len() > 1) {
        return Err("invalid_risk_inputs".into());
    }
    let docs = !paths.is_empty() && paths.iter().all(|p| documentation(p));
    let mut missing = Vec::new();
    if paths.is_empty() {
        missing.push("unknown_paths");
    }
    if lines.is_none() {
        missing.push("unknown_size");
    }
    if risks.is_empty() {
        missing.push("unknown_risks");
    }
    if requirements == "unknown" {
        missing.push("unknown_requirements");
    }
    if coverage == "unknown" || (coverage == "n/a" && !docs) {
        missing.push("unknown_coverage");
    }
    let patterns = profile::patterns()
        .and_then(|list| {
            list.into_iter()
                .map(|p| Some((pattern(&p).ok()?, format!("{p}/"))))
                .collect::<Option<Vec<_>>>()
        })
        .unwrap_or_else(|| {
            missing.push("unknown_profile");
            vec![]
        });
    let mut matches = BTreeMap::new();
    for &path in &paths {
        let mut hits = if docs { BTreeSet::new() } else { signals(path) };
        if patterns
            .iter()
            .any(|(matcher, prefix)| matcher.is_match(path) || path.starts_with(prefix))
        {
            hits.insert("sensitive_path");
        }
        if !hits.is_empty() {
            risks.extend(hits.iter().copied());
            matches.insert(path, hits);
        }
    }
    risks.remove("none");
    if coverage == "weak" {
        risks.insert("weak_coverage");
    }
    if matches!(requirements, "unclear" | "exploratory") {
        risks.insert(requirements);
    }
    if !docs && (paths.len() >= 10 || lines.unwrap_or(0) >= 300) {
        risks.insert("large_change");
    }
    let current = format!("{class}/{route}");
    let mut reasons: Vec<_> = risks
        .iter()
        .copied()
        .chain(missing.iter().copied())
        .collect();
    if docs {
        reasons.push("docs_only");
    }
    if reasons.is_empty() {
        reasons.push("bounded_change");
    }
    let conflict = (risks.contains("new-boundary") || route == "contract-first")
        && (route == "prototype-first" || requirements == "exploratory");
    if conflict {
        reasons.push("resolve_route_conflict");
    }
    let insufficient = conflict || !missing.is_empty();
    let mut recommended = current.as_str();
    if !insufficient {
        if risks.contains("new-boundary") {
            recommended = "major/contract-first";
        } else if requirements == "exploratory" && matches!(route, "spec" | "light") {
            recommended = if class == "major" {
                "major/prototype-first"
            } else {
                "minor/prototype-first"
            };
        } else if !risks.is_empty() && route == "light" {
            recommended = "minor/spec";
        }
    }
    Ok(
        json!({"advisory_only":true,"current":current,"recommended":recommended,"reasons":reasons,
        "insufficient_data":insufficient,"matches":matches,"files":paths.len(),"lines":lines}),
    )
}
