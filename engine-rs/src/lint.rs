//! Deterministic specification checks shared by lint-spec and spec_review.
use crate::{review, storage, workspace, Result};
use regex::Regex;
use serde_json::{json, Value};
use std::{collections::BTreeMap, fs, path::Path, sync::LazyLock};

const HEADINGS: [&str; 8] = [
    "Goal",
    "Context",
    "Behaviour",
    "Unchanged",
    "Code impact",
    "Non-goals",
    "Decisions",
    "Open questions",
];
const PLACEHOLDERS: [&str; 8] = [
    "<task>",
    "<ticket>",
    "<trigger/event>",
    "<state>",
    "<observable outcome>",
    "<unwanted condition>",
    "<existing condition>",
    "<preserved behaviour>",
];
pub const ROLE: &str = "deliver-spec-linter";

macro_rules! pattern {
    ($s:literal) => {{
        static RE: LazyLock<Regex> = LazyLock::new(|| Regex::new($s).unwrap());
        &*RE
    }};
}

#[derive(Default)]
struct Sections<'a> {
    headings: Vec<&'a str>,
    bodies: BTreeMap<&'a str, Vec<&'a str>>,
    scope: Vec<&'a str>,
}
impl<'a> Sections<'a> {
    fn parse(text: &'a str) -> Self {
        let mut sections = Self::default();
        let mut current = None;
        let mut fence = false;
        for line in text.split_terminator([
            '\n', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\u{85}', '\u{2028}', '\u{2029}',
        ]) {
            if line.trim_start().starts_with("```") {
                fence = !fence;
            }
            if let Some(title) = line.strip_prefix("## ").filter(|_| !fence) {
                let title = title.trim();
                sections.headings.push(title);
                sections.bodies.entry(title).or_default();
                current = Some(title);
            } else if let Some(title) = current {
                sections.bodies.get_mut(title).unwrap().push(line);
            }
            if !current.is_some_and(|s| s.eq_ignore_ascii_case("non-goals")) {
                sections.scope.push(line)
            }
        }
        sections
    }
}

fn safeguard(scope: &str) -> bool {
    let clauses = pattern!(r"(?i)[.!?;\n]|\bbut\b");
    let controls =
        pattern!(r"(?i)\b(LIMIT|batch\w*|chunk\w*|kill[- ]?switch|feature[- ]?flag|throttl\w*)\b");
    let before = pattern!(r"(?i)\b(?:no|without|neither|nor|not|never|avoid|skip|omit)\b|n['’]t\b");
    let after = pattern!(
        r"(?i)^\s*(?:(?:is|are|was|were|will be|shall be|must be)\s+)?(?:explicitly\s+)?(?:not|absent|unsupported|omitted|out of scope)\b"
    );
    for clause in clauses.split(&scope.replace('`', "")) {
        // A negation applies to the remaining list in this clause. "Not only"
        // and "no more" are exceptions, not negations of the safeguard.
        let negated = before
            .find_iter(clause)
            .find(|m| !pattern!(r"(?i)^(?:no\s+more|not\s+only)\b").is_match(&clause[m.start()..]));
        for guard in controls.find_iter(clause) {
            if negated.is_some_and(|m| m.start() < guard.start()) {
                break;
            }
            if !after.is_match(&clause[guard.end()..]) {
                return true;
            }
        }
    }
    false
}
fn path_like(s: &str) -> bool {
    let extension = pattern!(
        r"(?i)\.(?:py|go|ts|tsx|js|jsx|sh|md|json|ya?ml|sql|rs|java|rb|c|h|cc|cpp|hpp|proto|toml)$"
    );
    !s.is_empty()
        && !s.starts_with("http://")
        && !s.starts_with("https://")
        && !s.contains(' ')
        && (s.contains('/') || matches!(s, "Makefile" | "Dockerfile") || extension.is_match(s))
}

#[derive(Default)]
struct Findings(Vec<Value>);
impl Findings {
    fn add(&mut self, severity: &str, location: &str, rule: &str, summary: &str, fix: &str) {
        self.0.push(json!({
            "id":format!("LINT-{}",self.0.len()+1),
            "severity":severity,
            "owner":"orchestrator",
            "location":location,
            "rule":rule,
            "summary":summary,
            "fix":fix,
            "source":ROLE
        }));
    }
    fn structure(&mut self, path: &str, sections: &Sections) {
        let missing = HEADINGS
            .into_iter()
            .filter(|h| !sections.bodies.contains_key(h))
            .collect::<Vec<_>>();
        if !missing.is_empty() {
            let names = missing.join(", ");
            self.add(
                "BLOCKER",
                path,
                "Template structure",
                &format!("Missing required section(s): {names}."),
                &format!("Add the missing ## sections in template order: {names}."),
            );
        } else if !HEADINGS
            .iter()
            .map(|h| sections.headings.iter().position(|v| v == h))
            .is_sorted()
        {
            self.add(
                "MAJOR",
                path,
                "Template structure",
                "Required sections are out of template order.",
                &format!("Reorder sections to match: {}.", HEADINGS.join(", ")),
            );
        }
    }
    fn placeholders(&mut self, path: &str, text: &str) {
        let lower = text.to_lowercase();
        let mut found = PLACEHOLDERS
            .into_iter()
            .filter(|p| lower.contains(p))
            .collect::<Vec<_>>();
        for m in pattern!(r"\b(TODO|TBD)\b|\?\?\?").find_iter(text) {
            if !found.contains(&m.as_str()) {
                found.push(m.as_str())
            }
        }
        if !found.is_empty() {
            self.add(
                "MAJOR",
                path,
                "No placeholders",
                &format!("Unresolved placeholder text found: {}.", found.join(", ")),
                "Replace all template placeholders and TODO/TBD markers with concrete content.",
            );
        }
    }
    fn contracts(&mut self, path: &str, sections: &Sections) {
        let vague = pattern!(
            r"(?i)\b(feel fast|feels?\s+(?:slow|fast|awkward)|intuitive|good results|clean and modern|look nice|user[- ]friendly|seamlessly)\b"
        );
        for (title, prefix) in [("Behaviour", 'B'), ("Unchanged", 'U')] {
            let Some(lines) = sections.bodies.get(title) else {
                continue;
            };
            let loc = format!("{path}#{title}");
            let mut found = false;
            for line in lines {
                let Some(c) = pattern!(r"^\s*(?:[-*]\s+)?([BU]\d+)\b(.*)$").captures(line) else {
                    continue;
                };
                let id = &c[1];
                if !id.starts_with(prefix) {
                    continue;
                }
                found = true;
                let body = c[2].trim();
                if vague.is_match(body) {
                    self.add(
                        "MAJOR",
                        &loc,
                        "Testable contracts",
                        &format!("Contract {id} uses subjective/untestable wording: '{body}'."),
                        &format!("Rewrite {id} in EARS form with an observable, verifiable trigger and outcome."),
                    );
                } else if !pattern!(r"\b(?:WHEN|WHILE|IF)\b").is_match(body)
                    || !body.contains("THE SYSTEM SHALL")
                {
                    self.add(
                        "MINOR",
                        &loc,
                        "Testable contracts (EARS)",
                        &format!("Contract {id} does not strictly follow EARS form (WHEN/WHILE/IF ... THE SYSTEM SHALL ...)."),
                        &format!("Format {id} using EARS keywords (WHEN/WHILE/IF ... THE SYSTEM SHALL ...)."),
                    );
                }
            }
            if !found && prefix == 'B' {
                self.add(
                    "MAJOR",
                    &loc,
                    "Testable contracts",
                    "Behaviour section has no numbered B* contract entries.",
                    "Add at least one numbered observable EARS contract (e.g. - B1 WHEN ... THE SYSTEM SHALL ...).",
                );
            }
        }
    }
    fn impact(&mut self, path: &str, lines: &[&str], root: &str) {
        let text = lines.join("\n");
        let loc = format!("{path}#Code impact");
        if !pattern!(r"[\s,()\[\]]+")
            .split(&text)
            .any(|s| path_like(s.trim_matches(['`', '\'', '"', '.', ':', ';', '*'])))
        {
            self.add(
                "MAJOR",
                &loc,
                "Derivable scope",
                "Code impact does not name any concrete file or directory path.",
                "List exact file paths (or directory + files) to derive implementer scope_paths.",
            );
        } else if !root.is_empty() {
            for cap in pattern!(r"`([^`]+)`").captures_iter(&text) {
                let token = &cap[1];
                if !path_like(token.trim()) {
                    continue;
                }
                let full = Path::new(root).join(token.trim_start_matches(['.', '/']));
                if !full.exists() && !full.parent().is_some_and(Path::is_dir) {
                    self.add(
                        "MINOR",
                        &loc,
                        "Grounding",
                        &format!("Path `{token}` and its parent directory do not exist under {root}."),
                        &format!("Verify `{token}` is the intended path or document new directory creation."),
                    );
                }
            }
        }
    }
}

fn lint(path: &str, mode: &str, root: &str, text: &str) -> Result<Value> {
    let lightweight = match mode {
        "lightweight" => true,
        "repo-workflow" => false,
        _ => return Err("lint_failed".into()),
    };
    let text = text.replace("\r\n", "\n").replace('\r', "\n");
    let sections = Sections::parse(&text);
    let mut issues = Findings::default();
    if lightweight {
        issues.structure(path, &sections)
    }
    issues.placeholders(path, &text);
    let scope = sections.scope.join("\n");
    let scan = if lightweight {
        issues.contracts(path, &sections);
        if let Some(lines) = sections.bodies.get("Code impact") {
            issues.impact(path, lines, root)
        }
        ["Goal", "Context", "Behaviour", "Decisions"]
            .map(|k| {
                sections
                    .bodies
                    .get(k)
                    .map_or_else(String::new, |v| v.join("\n"))
            })
            .join("\n")
    } else {
        scope.clone()
    };
    let bulk = pattern!(
        r"(?i)(?:DELETE\s+FROM|UPDATE\s+\S+\s+SET|TRUNCATE\s+|DROP\s+TABLE|\bbulk\s+delete\b|\bbackfill\w*\b)"
    );
    if bulk.is_match(&scan) && !safeguard(&scope) {
        issues.add(
            "MAJOR",
            path,
            "Destructive / bulk operations",
            "Spec mentions bulk or destructive data operations without batching/LIMIT, throttling, or kill-switch safeguards.",
            "Specify batching or LIMIT, lock impact at volume, and a kill switch or feature flag.",
        );
    }
    let verdict = if issues.0.iter().any(|i| i["severity"] != "MINOR") {
        "OBJECTIONS"
    } else {
        "NO_OBJECTIONS"
    };
    let doc = json!({"reviewer":ROLE,"mode":mode,"created_at":review::stamp(),"verdict":verdict,"issues":issues.0,"positive_notes":[]});
    if !review::valid(&doc) {
        return Err("lint_failed".into());
    }
    Ok(doc)
}

pub fn reports(s: &Value, file: &Path) -> Result<Vec<Value>> {
    let cfg = &s["config"];
    let mode = cfg
        .get("spec_mode")
        .map_or(Some("lightweight"), Value::as_str)
        .ok_or("lint_failed")?;
    let specs = cfg["specs"]
        .as_array()
        .filter(|a| !a.is_empty())
        .ok_or("lint_failed")?;
    // A resumed workflow can be missing its report directory.
    let parent = file.parent().ok_or("unsafe_path")?;
    fs::create_dir_all(parent).map_err(|_| "lint_failed")?;
    let mut docs = vec![];
    for (n, spec) in specs.iter().enumerate() {
        let name = spec.as_str().ok_or("lint_failed")?;
        let path = workspace::safe_relative(name)?;
        let bytes = workspace::read_regular(&path).map_err(|_| "lint_failed")?;
        let doc = lint(
            name,
            mode,
            ".",
            std::str::from_utf8(&bytes).map_err(|_| "lint_failed")?,
        )?;
        let output = if n == 0 {
            file.to_owned()
        } else {
            file.with_extension(format!("{n}.json"))
        };
        if output.is_symlink() {
            return Err(format!("symlink_path:{}", output.display()));
        }
        storage::atomic(&output, &doc).map_err(|_| "lint_failed")?;
        docs.push(doc);
    }
    Ok(docs)
}

const USAGE: &str = usage!(
    "lint-spec",
    "<spec_path> [--mode lightweight|repo-workflow] [--root <worktree_root>] [--out <report.json>]"
);
pub fn cli(args: &[String]) -> Result<i32> {
    let (path, rest) = args.split_first().ok_or(USAGE)?;
    let (mut mode, mut root, mut out) = ("lightweight", "", "");
    let mut args = rest.iter().map(String::as_str);
    while let Some(k) = args.next() {
        // Match the legacy wrapper's failed shift on a missing option value.
        if args.len() == 0 && matches!(k, "--mode" | "--root" | "--out") {
            return Ok(1);
        }
        match k {
            "--mode" => mode = args.next().ok_or(USAGE)?,
            "--root" => root = args.next().ok_or(USAGE)?,
            "--out" => out = args.next().ok_or(USAGE)?,
            "--help" | "-h" => {
                println!("{USAGE}");
                return Ok(0);
            }
            _ => return Err(format!("Unknown argument: {k}")),
        }
    }
    if !matches!(mode, "lightweight" | "repo-workflow") {
        return Err(format!(
            "Unknown mode: {mode} (expected: lightweight, repo-workflow)"
        ));
    }
    if !Path::new(path).is_file() {
        return Err(format!("Missing spec file: {path}"));
    }
    let text = fs::read_to_string(path).map_err(|e| e.to_string())?;
    let doc = lint(path, mode, root, &text)?;
    if out.is_empty() {
        println!("{}", serde_json::to_string_pretty(&doc).unwrap())
    } else {
        let file = Path::new(out);
        if file.is_symlink() {
            return Err("unsafe_output".into());
        }
        if let Some(dir) = file.parent().filter(|p| !p.as_os_str().is_empty()) {
            fs::create_dir_all(dir).map_err(|e| e.to_string())?
        }
        storage::atomic(
            &std::env::current_dir()
                .map_err(|e| e.to_string())?
                .join(file),
            &doc,
        )?;
    }
    Ok(i32::from(doc["verdict"] == "OBJECTIONS"))
}
