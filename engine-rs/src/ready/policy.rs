use super::*;
use std::io::{self, IsTerminal, Write};

fn exact(v: &Value, fields: &[&str]) -> Result<()> {
    if !v
        .as_object()
        .is_some_and(|o| o.len() == fields.len() && fields.iter().all(|k| o.contains_key(*k)))
    {
        return Err("invalid_policy_fields".into());
    }
    Ok(())
}

pub fn origin() -> Result<String> {
    gate::origin_hash()?;
    let url = gate::git(&["remote", "get-url", "--all", "origin"])?;
    let repo = [
        "https://github.com/",
        "git@github.com:",
        "ssh://git@github.com/",
    ]
    .iter()
    .find_map(|prefix| url.strip_prefix(prefix))
    .ok_or("github_origin_required")?;
    let repo = repo.strip_suffix(".git").unwrap_or(repo);
    if !repo
        .split_once('/')
        .is_some_and(|(o, r)| identifier(o) && identifier(r))
    {
        return Err("invalid_repository".into());
    }
    Ok(repo.to_owned())
}

fn clean(p: &str) -> Result<()> {
    if !profile::relative(p)
        || !profile::printable(p)
        || p.contains(['*', '?', '[', ']', ':'])
        || p.split('/')
            .any(|v| v.trim() != v || v.ends_with('.') || v.eq_ignore_ascii_case(".git"))
    {
        return Err("ambiguous_path".into());
    }
    workspace::safe_relative(p)?;
    Ok(())
}

fn within(paths: &Value, p: &str) -> bool {
    paths.as_array().is_some_and(|a| {
        a.iter()
            .filter_map(Value::as_str)
            .any(|root| Path::new(p).starts_with(root))
    })
}

// Preserve the original tokens too, so mixed-case spellings of a single
// sensitive word remain forbidden. Split AuthService, APIKey and migrate2.
fn sensitive(p: &str) -> bool {
    let mut names = format!("{p} ");
    let mut chars = p.chars().peekable();
    let mut prev = ' ';
    while let Some(c) = chars.next() {
        if c.is_uppercase()
            && (prev.is_lowercase()
                || prev.is_uppercase() && chars.peek().is_some_and(|n| n.is_lowercase()))
            || c.is_numeric() != prev.is_numeric()
        {
            names.push(' ');
        }
        names.push(c);
        prev = c;
    }
    let signals = crate::advice::signals(&names);
    signals.contains("auth")
        || signals.contains("migration")
        || names
            .to_lowercase()
            .split(|c: char| !c.is_alphanumeric())
            .any(|x| {
                matches!(
                    x,
                    "security"
                        | "secret"
                        | "secrets"
                        | "password"
                        | "passwords"
                        | "credential"
                        | "credentials"
                        | "tokens"
                        | "token"
                        | "key"
                        | "keys"
                        | "pem"
                        | "env"
                        | "migrate"
                        | "oauth2"
                        | "login"
                        | "acl"
                        | "rbac"
                )
            })
}

fn path(template: &Value, plan: &Value, p: &str) -> Result<()> {
    if !within(&template["allowed_paths"], p) {
        return Err("forbidden_or_sensitive_change".into());
    }
    check_denials(template, plan, p)
}

fn check_denials(template: &Value, plan: &Value, p: &str) -> Result<()> {
    clean(p)?;
    let lower = p.to_lowercase();
    if template["forbidden_paths"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .any(|root| Path::new(&lower).starts_with(root.to_lowercase()))
        || sensitive(p)
        || [
            ".agents",
            ".claude",
            ".github",
            ".deliver.yaml",
            ".gitmodules",
            ".gitattributes",
            ".gitignore",
        ]
        .iter()
        .any(|d| Path::new(&lower).starts_with(d))
    {
        return Err("forbidden_or_sensitive_change".into());
    }
    for rule in plan["sensitive_paths"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
    {
        if Path::new(&lower).starts_with(rule.to_lowercase())
            || crate::advice::pattern(&rule.to_lowercase())?.is_match(&lower)
        {
            return Err("sensitive_path".into());
        }
    }
    Ok(())
}

pub fn scope(grant: &Value, a: &Value) -> Result<()> {
    let name = field(a, "template")?;
    let resolution = &grant["resolved"][name];
    let state = &claim_state(grant, a)?;
    for file in gate::files(state)?.as_array().unwrap() {
        path(
            &grant["policy"]["templates"][name],
            &resolution["plan"],
            file.as_str().ok_or("invalid_path")?,
        )?;
    }
    let analysis = crate::analysis::analyze(state)?;
    if analysis["recommended_labels"] != json!([])
        || analysis["warnings"]
            .as_array()
            .unwrap()
            .iter()
            .any(|w| w == "incomplete_base_policy_or_ci")
    {
        return Err("unapproved_label_policy".into());
    }
    Ok(())
}

fn template(t: &Value, p: &Value, sha: &str) -> Result<Value> {
    exact(
        t,
        &[
            "route",
            "class",
            "order",
            "config",
            "allowed_paths",
            "forbidden_paths",
        ],
    )?;
    for k in ["route", "class", "order"] {
        if field(t, k)?.is_empty() {
            return Err("invalid_template".into());
        }
    }
    for k in ["allowed_paths", "forbidden_paths"] {
        let mut seen = std::collections::BTreeSet::new();
        for v in t[k].as_array().ok_or("invalid_path_list")? {
            let s = v.as_str().ok_or("invalid_path")?;
            clean(s)?;
            if !seen.insert(s.to_lowercase()) {
                return Err("duplicate_path".into());
            }
        }
    }
    let c = &t["config"];
    if c.get("spec_mode")
        .is_some_and(|v| !matches!(v.as_str(), Some("lightweight" | "repo-workflow")))
    {
        return Err("invalid_spec_mode".into());
    }
    if c["auto_publish"] != true
        || c["required_checks"].as_array().is_none_or(Vec::is_empty)
        || c.get("labels").is_some_and(|l| *l != json!([]))
        || c["auto_labels"] == true
        || c["main_checkout"] == "interactive"
        || c["notifications"] == true
    {
        return Err("unsafe_publication_policy".into());
    }
    if let Some(r) = c.get("regression") {
        if r.as_object().is_none_or(|o| {
            o.keys().any(|k| {
                !matches!(
                    k.as_str(),
                    "path" | "id" | "format" | "targeted" | "baseline_skips"
                )
            })
        }) {
            return Err("invalid_regression".into());
        }
        clean(field(r, "path")?)?;
    }
    let project = profile::load()?;
    for row in gate::entries(&project)? {
        if gate::entries(c)?
            .iter()
            .any(|item| row["id"] == item["id"] && row != *item)
        {
            return Err("project_check_override".into());
        }
    }
    let req = json!({"command":"init","route":t["route"],"klass":t["class"],"order":t["order"],"base":p["base"],"diff_base":sha,"forge":"github","shadow":false});
    let (mut state, plan) = crate::intake::resolve_task(&req, c.clone(), false)?;
    if plan["approval"] == "required" {
        return Err("profile_approval_required".into());
    }
    if state["config"].get("labels").is_none() {
        state["config"]["labels"] = json!([])
    }
    for k in ["product", "tests", "contracts", "specs"] {
        for item in state["config"][k].as_array().into_iter().flatten() {
            let root = item.as_str().ok_or("invalid_scope")?;
            if k == "specs" && matches!(root, ".agents/deliver/plan.md" | ".agents/deliver/spec.md")
            {
                continue;
            }
            path(t, &plan, root)?;
        }
    }
    Ok(json!({"state":state,"plan":plan}))
}

pub fn fresh(p: &Value) -> Result<()> {
    // Only the deadline is optional. Authorization always requires the
    // operator's terminal challenge and the complete reviewed policy digest.
    match p["expires_at"].as_str() {
        Some("never") if p["base_mode"] == "rolling" => (),
        Some("never") => return Err("never_requires_rolling".into()),
        _ => {
            let deadline = issues::stamp(&p["expires_at"])?;
            if deadline <= chrono::DateTime::<chrono::Utc>::from(std::time::SystemTime::now()) {
                return Err("expired_policy".into());
            }
        }
    }
    Ok(())
}

pub fn binary() -> Result<(PathBuf, String)> {
    let binary = crate::engine_path().map_err(|_| "missing_engine")?;
    let hash = gate::hash(fs::read(&binary).map_err(|_| "missing_engine")?);
    Ok((binary, hash))
}

pub fn claim_state(grant: &Value, a: &Value) -> Result<Value> {
    let mut state = grant["resolved"][field(a, "template")?]["state"].clone();
    if !crate::state::sha(&a["base_sha"], true)
        || (grant["policy"]["base_mode"] != "rolling" && a["base_sha"] != grant["base_sha"])
    {
        return Err("wrong_claim_base".into());
    }
    state["diff_base"] = a["base_sha"].clone();
    Ok(state)
}

fn resolve(p: &Value, repo: &str, previous: Option<&Value>) -> Result<Value> {
    let mut fields = vec![
        "version",
        "repository",
        "base",
        "expires_at",
        "max_parallel_tasks",
        "trusted_labelers",
        "templates",
    ];
    if let Some(mode) = p.get("base_mode") {
        if !matches!(mode.as_str(), Some("rolling" | "pinned")) {
            return Err("invalid_base_mode".into());
        }
        fields.push("base_mode");
    }
    exact(p, &fields)?;
    if p["version"] != 1
        || p["repository"] != repo
        || p["max_parallel_tasks"].as_u64().unwrap_or(0) == 0
        || p["trusted_labelers"]
            .as_array()
            .is_none_or(|a| a.is_empty() || a.iter().any(|v| !v.as_str().is_some_and(identifier)))
    {
        return Err("invalid_policy".into());
    }
    fresh(p)?;
    let base = field(p, "base")?;
    gate::git(&["check-ref-format", &format!("refs/heads/{base}")])?;
    if base.starts_with('-') || !profile::printable(base) {
        return Err("invalid_base".into());
    }
    let sha = crate::publish::remote(base)?;
    if !crate::state::sha(&json!(sha), true) {
        return Err("base_unavailable".into());
    }
    if let Some(old) = previous {
        rolling::advance(old, p, &sha)?;
    }
    let mut resolved = json!({});
    for (name, t) in p["templates"]
        .as_object()
        .filter(|v| !v.is_empty())
        .ok_or("missing_templates")?
    {
        if !identifier(name) {
            return Err("invalid_template_name".into());
        }
        resolved[name] = template(t, p, &sha)?;
    }
    let (binary, hash) = binary()?;
    Ok(
        json!({"policy":p,"resolved":resolved,"project":profile::load()?,"engine":binary,"binary_digest":hash,"base_sha":sha,"origin_hash":gate::origin_hash()?,"permissions":["needs-human","commit","push","open-pr","observe-ci","retry-ci-capacity"]}),
    )
}

mod rolling;

pub fn live(grant: &Value, repo: &str, previous: Option<&Value>) -> Result<Value> {
    if grant.is_null() {
        return Err("authorization_required".into());
    }
    let mut current = resolve(&grant["policy"], repo, previous)?;
    verify_plan(grant, &mut current, previous.is_some())
}

fn verify_plan(grant: &Value, current: &mut Value, rolling: bool) -> Result<Value> {
    let head = current["base_sha"].clone();
    if rolling {
        // Only these three fields vary with the tip. Compare all other
        // resolved inputs, including check provenance, against the grant.
        current["base_sha"] = grant["base_sha"].clone();
        for r in current["resolved"].as_object_mut().unwrap().values_mut() {
            for k in ["state", "plan"] {
                r[k]["diff_base"] = grant["base_sha"].clone();
            }
        }
    }
    if digest(current) != grant["digest"] {
        return Err("grant_binding_changed".into());
    }
    Ok(head)
}

pub(super) fn review_base(grant: &Value, repo: &str, old: &Value) -> Result<Value> {
    if grant["policy"]["base_mode"] != "rolling" {
        return Err("rolling_required".into());
    }
    let mut current = resolve(&grant["policy"], repo, None)?;
    let head = verify_plan(grant, &mut current, true)?;
    let files = rolling::changes(
        old,
        &grant["policy"],
        head.as_str().ok_or("base_unavailable")?,
    )?;
    let mut plan = json!({"repository":repo,"base":grant["policy"]["base"],"from":old,"to":head,"changes":files,
        "generation":grant["generation"],"policy_digest":grant["digest"]});
    plan["review"] = json!(digest(&plan));
    plan["status"] = json!(if *old == head { "current" } else { "review" });
    Ok(plan)
}

pub fn authorize(file: &str, repo: &str) -> Result<Value> {
    let raw = fs::read_to_string(file).map_err(|_| "policy_unreadable")?;
    let p = profile::strict(&raw).ok_or("invalid_policy_json")?;
    let mut grant = resolve(&p, repo, None)?;
    if !io::stdin().is_terminal() || !io::stderr().is_terminal() {
        return Err("operator_terminal_required".into());
    }
    if p["expires_at"] == "never" {
        writeln!(
            io::stderr().lock(),
            "No expiry. Revoke this grant with ready revoke in the authorized clone."
        )
        .map_err(|_| "terminal_error")?;
    }
    let challenge = format!("approve {}", storage::uuid4()?);
    writeln!(
        io::stderr().lock(),
        "{}\nReview the complete grant and enter the following line to authorize\n{challenge}",
        crate::canonical::document(&grant, true)
    )
    .map_err(|_| "terminal_error")?;
    let mut line = String::new();
    io::stdin()
        .read_line(&mut line)
        .map_err(|_| "terminal_error")?;
    if line != format!("{challenge}\n") {
        return Err("confirmation_mismatch".into());
    }
    grant["digest"] = json!(digest(&grant));
    grant["generation"] = json!(storage::uuid4()?);
    live(&grant, repo, None)?;
    Ok(grant)
}
