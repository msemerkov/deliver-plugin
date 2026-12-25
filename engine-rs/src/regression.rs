//! Normalize runner reports. Malformed or ambiguous results cannot prove a pass.
use regex::Regex;
use serde_json::{json, Value};
use std::{collections::BTreeSet, path::Path, sync::LazyLock};

pub struct Case {
    pub name: String,
    pub status: String,
    message: String,
    pub source: Option<String>,
}
#[derive(Default)]
pub struct Report {
    pub cases: Vec<Case>,
    discovery: Vec<String>,
}
const ASSERT: &str = r"(?:[\w.]+\.)?(?:AssertionError|AssertionFailedError|JestAssertionError)";
static PREFIX: LazyLock<Regex> = LazyLock::new(|| Regex::new(&format!(r"^{ASSERT}\b")).unwrap());
static EXACT: LazyLock<Regex> = LazyLock::new(|| Regex::new(&format!("^{ASSERT}$")).unwrap());
static FAILURE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(&format!(r"(?m)^{ASSERT}\b|^Error: expect\(")).unwrap());

// ElementTree matches unqualified names only. roxmltree's string overload
// would also match an unrelated namespaced element with the same local name.
fn tag(node: &roxmltree::Node<'_, '_>, name: &str) -> bool {
    node.tag_name().namespace().is_none() && node.has_tag_name(name)
}
fn junit(data: &[u8]) -> Option<Report> {
    let doc = roxmltree::Document::parse(std::str::from_utf8(data).ok()?).ok()?;
    let root = doc.root_element();
    if !tag(&root, "testsuite") && !tag(&root, "testsuites") {
        return None;
    }
    let mut report = Report::default();
    for discovery in root.children().filter(|n| tag(n, "discovery")) {
        for child in discovery.children().filter(|n| tag(n, "test")) {
            report
                .discovery
                .push(child.attribute("id").unwrap_or("").into());
        }
    }
    // Each nested suite declares totals for all descendants.
    for suite in root
        .descendants()
        .filter(|n| tag(n, "testsuite") || tag(n, "testsuites"))
    {
        let mut counts = [0usize; 4];
        for test in suite.descendants().filter(|n| tag(n, "testcase")) {
            counts[0] += 1;
            counts[1] += usize::from(test.children().any(|n| tag(&n, "failure")));
            counts[2] += usize::from(
                test.attribute("status") == Some("skipped")
                    || test.children().any(|n| tag(&n, "skipped")),
            );
        }
        for (key, n) in ["tests", "failures", "skipped", "errors"]
            .into_iter()
            .zip(counts)
        {
            if let Some(value) = suite.attribute(key) {
                if value.trim().parse::<usize>().ok()? != n {
                    return None;
                }
            }
        }
    }
    for test in root.descendants().filter(|n| tag(n, "testcase")) {
        let name = [
            test.attribute("classname").unwrap_or(""),
            test.attribute("name")?,
        ]
        .into_iter()
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join(".");
        let source = test.attribute("file").map(String::from);
        let status = test.attribute("status").unwrap_or("run");
        let mut failures = test.children().filter(|n| tag(n, "failure"));
        let failure = failures.next();
        if failures.next().is_some() || test.children().any(|n| tag(&n, "error")) {
            return None;
        }
        let skip = test.children().any(|n| tag(&n, "skipped"));

        let skipped = skip || !matches!(status, "run" | "passed" | "failed");
        let mut message = String::new();
        let status = if let Some(f) = failure {
            if skipped || status == "passed" {
                return None;
            }
            let msg = f.attribute("message").unwrap_or("");
            let text = f.text().unwrap_or("");
            if let Some(kind) = f.attribute("type") {
                if !EXACT.is_match(kind) {
                    return None;
                }
            } else if !PREFIX.is_match(if msg.trim().is_empty() {
                text.trim()
            } else {
                msg.trim()
            }) {
                return None;
            }
            message = [f.attribute("type").unwrap_or(""), msg, text].join("\n");
            "failed"
        } else if skipped {
            if matches!(status, "passed" | "failed") {
                return None;
            }
            "skipped"
        } else if status == "failed" {
            return None;
        } else {
            "passed"
        };
        report.cases.push(Case {
            name,
            status: status.into(),
            message,
            source,
        });
    }
    Some(report)
}
fn truth(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64() != Some(0.),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}
pub fn parse(fmt: &str, data: &[u8]) -> Option<Report> {
    if fmt == "junit" {
        return junit(data);
    }
    let doc: Value = serde_json::from_slice(data).ok()?;
    let mut out = Report::default();
    match fmt {
        "pytest" => {
            let summary = &doc["summary"];
            if doc.get("summary").is_some_and(|x| !x.is_object())
                || summary["total"] == 0
                || truth(&summary["error"])
                || truth(&summary["errors"])
            {
                return None;
            }
            for t in doc["tests"].as_array()? {
                let name = t["nodeid"].as_str()?;
                let status = t["outcome"].as_str()?;
                let call = &t["call"];
                if t.get("call").is_some_and(|c| !c.is_object())
                    || call.get("crash").is_some_and(|c| !c.is_object())
                {
                    return None;
                }
                if status != "skipped"
                    && (call["outcome"] != status
                        || ["setup", "teardown"].iter().any(|p| {
                            t.get(*p).is_some_and(|v| {
                                !v.is_object() || v.get("outcome").is_some_and(|o| o != "passed")
                            })
                        }))
                {
                    return None;
                }
                let msg = &call["crash"]["message"];
                let message = if truth(msg) {
                    msg.as_str()?
                } else {
                    call["longrepr"].as_str().unwrap_or("")
                };
                out.cases.push(Case {
                    name: name.into(),
                    status: status.into(),
                    message: message.into(),
                    source: Some(name.split("::").next()?.into()),
                })
            }
        }
        "jest" => {
            if doc["numTotalTests"] == 0 || truth(&doc["numRuntimeErrorTestSuites"]) {
                return None;
            }
            for suite in doc["testResults"].as_array()? {
                let source = suite["name"].as_str().filter(|s| !s.trim().is_empty())?;
                for t in suite["assertionResults"].as_array()? {
                    let mut message = String::new();
                    if let Some(m) = t.get("failureMessages") {
                        message = m
                            .as_array()?
                            .iter()
                            .map(Value::as_str)
                            .collect::<Option<Vec<_>>>()?
                            .join("\n")
                    }
                    if let Some(d) = t.get("failureDetails") {
                        if d.as_array()?.iter().any(|v| truth(&v["matcherResult"])) {
                            message.insert_str(0, "AssertionError ")
                        }
                    }
                    out.cases.push(Case {
                        name: t["fullName"].as_str()?.into(),
                        status: t["status"].as_str()?.into(),
                        message,
                        source: Some(source.into()),
                    })
                }
            }
        }
        _ => return None,
    }
    Some(out)
}
impl Report {
    pub fn inventory(&self, b: &Value, red: bool, previous: &BTreeSet<String>) -> Value {
        let ids: BTreeSet<_> = self.discovery.iter().cloned().collect();
        let target = b["test_id"].as_str().unwrap_or("");
        let mut names: Vec<_> = self.cases.iter().map(|t| t.name.as_str()).collect();
        names.sort();
        if ids.contains("")
            || ids.len() != self.discovery.len()
            || !ids.contains(target)
            || !previous.is_subset(&ids)
            || (!red && previous.is_empty())
            || (if red {
                names != [target]
            } else {
                names.into_iter().ne(ids.iter().map(String::as_str))
            })
            || self
                .cases
                .iter()
                .any(|t| t.name == target && t.source.as_deref() != b["test_path"].as_str())
        {
            return json!([]);
        }
        json!(ids)
    }
    pub fn verified(&self, cfg: &Value, cwd: &Path, red: bool) -> bool {
        let spec = &cfg["regression"];
        let mut found = false;
        for t in &self.cases {
            if spec["targeted"] == true
                && t.status == "skipped"
                && !spec["baseline_skips"]
                    .as_array()
                    .is_some_and(|a| a.iter().any(|v| v == &t.name))
            {
                return false;
            }
            if spec["id"] != t.name {
                if !matches!(
                    t.status.as_str(),
                    "passed" | "skipped" | "pending" | "todo" | "disabled"
                ) {
                    return false;
                }
                continue;
            }
            if found {
                return false;
            }
            found = true;
            if let Some(path) = t.source.as_ref().filter(|p| !p.is_empty()) {
                if cwd.join(path).canonicalize().ok()
                    != Some(cwd.join(spec["path"].as_str().unwrap_or("")))
                {
                    return false;
                }
            }
            if red {
                if t.status != "failed"
                    || !cfg["expected_failure"]
                        .as_str()
                        .is_some_and(|m| t.message.contains(m))
                    || !FAILURE.is_match(&t.message)
                {
                    return false;
                }
            } else if t.status != "passed" {
                return false;
            }
        }
        found
    }
}
