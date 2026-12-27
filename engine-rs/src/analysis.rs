//! Literal comparison only. Never run commands found in a workflow.
use crate::{
    gate::{changed, checks, git},
    state::field,
    workspace, Result,
};
use regex::Regex;
use serde_json::{json, Value};
use std::{collections::BTreeSet, path::Path, sync::LazyLock};

pub fn quote(word: &str) -> String {
    if !word.is_empty()
        && word
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"_@%+=:,./-".contains(&c))
    {
        word.to_string()
    } else {
        format!("'{}'", word.replace('\'', "'\"'\"'"))
    }
}

fn commands(text: &str, gitlab: bool, output: &mut BTreeSet<String>) {
    static RUN: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^(?:-\s+)?run:\s+(.+)$").unwrap());
    static CHECK: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"^(?:make |go (?:test|build|vet)|(?:npm|yarn|pnpm|bun|cargo|flutter|dart|gradle|mvn|poetry|uv|tox|pytest|ruff|eslint|golangci-lint|python3?|bash|sh)\b|\.?/?scripts/)").unwrap()
    });
    let mut block = None;
    for line in text.lines() {
        let mut content = line.trim_start();
        if content.is_empty() || content.starts_with('#') {
            continue;
        }
        let indent = line.len() - content.len();
        if block.is_some_and(|b| indent <= b) {
            block = None;
        }
        if gitlab && content == "script:" {
            block = Some(indent);
            continue;
        }
        if let Some(run) = RUN.captures(content).filter(|_| !gitlab) {
            content = run.get(1).unwrap().as_str().trim();
            if content.starts_with(['|', '>']) {
                block = Some(
                    indent
                        + if line.trim_start().starts_with("- ") {
                            2
                        } else {
                            0
                        },
                );
                continue;
            }
        } else if block.is_none() {
            continue;
        } else if gitlab {
            content = content.strip_prefix("- ").unwrap_or(content);
        }
        if content.len() >= 2
            && content.starts_with(['\'', '"'])
            && content.as_bytes().first() == content.as_bytes().last()
        {
            content = &content[1..content.len() - 1];
        }
        if content
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"_./:+=@ -".contains(&c))
            && CHECK.is_match(content)
        {
            output.insert(content.split_whitespace().collect::<Vec<_>>().join(" "));
        }
    }
}
fn strings(value: &Value) -> Result<Vec<String>> {
    value
        .as_array()
        .ok_or("invalid_list")?
        .iter()
        .map(|v| {
            v.as_str()
                .filter(|s| !s.trim().is_empty())
                .map(String::from)
                .ok_or("invalid_string".into())
        })
        .collect()
}

pub fn base_requirements(base: &str) -> Result<Vec<String>> {
    if git(&["ls-tree", "--name-only", base, "--", ".github/deliver.json"])?.is_empty() {
        return Ok(vec![]);
    }
    policy(base, &mut Default::default()).map_err(|_| "invalid_base_deliver_policy".into())
}
fn policy(
    base: &str,
    rules: &mut std::collections::BTreeMap<String, Vec<String>>,
) -> Result<Vec<String>> {
    let doc: Value =
        serde_json::from_str(&git(&["show", &format!("{base}:.github/deliver.json")])?)
            .map_err(|_| "invalid_policy")?;
    if !doc.is_object() {
        return Err("invalid_policy".into());
    }
    let required = strings(doc.get("required_checks").unwrap_or(&json!([])))?;
    if required.iter().collect::<BTreeSet<_>>().len() != required.len()
        || required
            .iter()
            .any(|c| c.trim() != c || !crate::profile::printable(c))
    {
        return Err("invalid_policy".into());
    }
    if let Some(labels) = doc.get("label_rules") {
        for (name, patterns) in labels.as_object().ok_or("invalid_policy")? {
            if name.trim().is_empty()
                || name.starts_with('-')
                || name.contains(',')
                || !crate::profile::printable(name)
            {
                return Err("invalid_policy".into());
            }
            rules.insert(name.clone(), strings(patterns)?);
        }
    }
    Ok(required)
}
#[derive(Default)]
struct Analysis {
    required: BTreeSet<String>,
    commands: BTreeSet<String>,
    warnings: Vec<&'static str>,
    labels: std::collections::BTreeMap<String, BTreeSet<String>>,
}
impl Analysis {
    fn scan(&mut self, base: &str) -> Result<()> {
        let paths = git(&[
            "ls-tree",
            "-r",
            "--name-only",
            "-z",
            base,
            "--",
            ".github",
            ".gitlab-ci.yml",
            ".claude/settings.json",
        ])?;
        let show = |p: &str| git(&["show", &format!("{base}:{p}")]);
        let mut rules = std::collections::BTreeMap::new();
        if paths.split('\0').any(|p| p == ".github/deliver.json") {
            let required = policy(base, &mut rules)?;
            self.required.extend(required);
        }
        let workflow = Regex::new(r"^\.github/workflows/[^/]+\.ya?ml$").unwrap();
        let mut gate = false;
        for path in paths
            .split('\0')
            .filter(|p| *p == ".gitlab-ci.yml" || workflow.is_match(p))
        {
            let text = show(path)?;
            gate |= text.contains("gate-files-check.sh") && text.contains("gate-change");
        }
        let mut files = vec![Path::new(".gitlab-ci.yml").to_path_buf()];
        if let Ok(entries) = std::fs::read_dir(".github/workflows") {
            files.extend(entries.flatten().map(|e| e.path()).filter(|p| {
                matches!(p.extension().and_then(|v| v.to_str()), Some("yml" | "yaml"))
            }));
        }
        for file in files.iter().filter(|p| p.is_file()) {
            if workspace::safe(file.to_str().ok_or("invalid_path")?).is_none()
                || file.metadata().map_err(|_| "metadata")?.len() > 1048576
            {
                self.warnings.push("symlink_or_large_workflow_skipped");
                continue;
            }
            let text = workspace::read_regular(file).map_err(|_| "invalid_workflow")?;
            commands(
                std::str::from_utf8(&text).map_err(|_| "invalid_text")?,
                file == Path::new(".gitlab-ci.yml"),
                &mut self.commands,
            );
        }
        if gate {
            let settings: Value = serde_json::from_str(&show(".claude/settings.json")?)
                .map_err(|_| "invalid_settings")?;
            for entry in settings["permissions"]["ask"]
                .as_array()
                .ok_or("no_rules")?
            {
                if let Some(pattern) = entry
                    .as_str()
                    .and_then(|v| v.strip_prefix("Edit(/"))
                    .and_then(|v| v.strip_suffix(')'))
                {
                    rules
                        .entry("gate-change".into())
                        .or_default()
                        .push(pattern.into());
                }
            }
        }
        for (name, patterns) in rules {
            if patterns.is_empty() {
                continue;
            }
            if patterns.iter().any(|p| {
                p.is_empty()
                    || p.starts_with(['/', '~'])
                    || p.contains('\0')
                    || p.split('/').any(|v| v == "..")
            }) {
                return Err("invalid_pattern".into());
            }
            let matches = changed(
                base,
                &patterns
                    .iter()
                    .map(|p| format!(":(glob){p}"))
                    .collect::<Vec<_>>(),
            )?;
            if !matches.is_empty() {
                self.labels.insert(name, matches);
            }
        }
        Ok(())
    }
}

pub fn analyze(s: &Value) -> Result<Value> {
    let mut a = Analysis::default();
    a.required.extend(strings(
        s["config"].get("required_checks").unwrap_or(&json!([])),
    )?);
    if a.scan(field(s, "diff_base")?).is_err() {
        a.warnings.push("incomplete_base_policy_or_ci");
    }
    if a.commands.is_empty() {
        a.warnings.push("no_simple_ci_commands_detected");
    }
    if !a.labels.is_empty() {
        a.warnings.push("review_label_effects_before_approval");
    }
    let mut local = BTreeSet::new();
    for check in checks(s)? {
        local.insert(
            strings(&check["argv"])?
                .iter()
                .map(|arg| quote(arg))
                .collect::<Vec<_>>()
                .join(" "),
        );
    }
    Ok(
        json!({"recommended_labels":a.labels.keys().collect::<Vec<_>>(),"label_matches":a.labels,"required_checks":a.required,"ci_commands":a.commands,"missing_local":a.commands.difference(&local).collect::<Vec<_>>(),"comparison":"literal_commands_only","warnings":a.warnings}),
    )
}
