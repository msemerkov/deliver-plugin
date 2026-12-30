use super::*;

// The high-water mark lives under the queue lock, outside the immutable
// operator grant. Do not fetch into a local branch or update a worktree.
pub(super) fn changes(old: &Value, policy: &Value, head: &str) -> Result<Vec<Value>> {
    if policy["base_mode"] != "rolling" || !crate::state::sha(old, true) {
        return Err("invalid_rolling_checkpoint".into());
    }
    let old = old.as_str().unwrap();
    if old == head {
        return Ok(Vec::new());
    }
    if gate::git(&["cat-file", "-e", &format!("{head}^{{commit}}")]).is_err() {
        crate::publish::fetch_commit(head)?;
    }
    gate::git(&[
        "--no-replace-objects",
        "merge-base",
        "--is-ancestor",
        old,
        head,
    ])
    .map_err(|_| "rolling_history_changed")?;
    let diff = gate::git(&[
        "--no-replace-objects",
        "diff-tree",
        "--no-commit-id",
        "-r",
        "--raw",
        "--no-renames",
        "--ignore-submodules=none",
        "-z",
        old,
        head,
        "--",
    ])?;
    let mut rows = diff.split_terminator('\0');
    let project = profile::load()?;
    let templates = policy["templates"].as_object().ok_or("invalid_policy")?;
    let mut changes = Vec::new();
    while let Some(meta) = rows.next() {
        let file = rows.next().ok_or("invalid_rolling_diff")?;
        clean(file)?;
        let modes = meta
            .strip_prefix(':')
            .ok_or("invalid_rolling_diff")?
            .split_whitespace()
            .take(2)
            .collect::<Vec<_>>();
        let regular = modes.len() == 2 && modes.iter().all(|m| matches!(*m, "000000" | "100644"));
        let class = if !regular || file == ".deliver.yaml" || file.starts_with(".git/") {
            "ineligible"
        } else if protected(file)
            || templates
                .values()
                .any(|t| check_denials(t, &project, file).is_err())
        {
            "review"
        } else if templates
            .values()
            .any(|t| within(&t["allowed_paths"], file))
        {
            "ordinary"
        } else {
            "merged_only"
        };
        changes.push(json!({"path":file,"class":class,"modes":modes}));
    }
    Ok(changes)
}

// Do not infer a review from a commit message, author or branch name.
// Only one first-parent step can be attributed to this PR.
fn trusted_merge(policy: &Value, old: &Value, head: &str) -> Result<bool> {
    let parents = gate::git(&["--no-replace-objects", "rev-list", "--parents", "-1", head])?;
    if parents.split_whitespace().nth(1) != old.as_str() {
        return Ok(false);
    }
    let repo = field(policy, "repository")?;
    let rows = issues::api(&[&format!("repos/{repo}/commits/{head}/pulls")])?;
    let [pr] = rows.as_array().ok_or("unknown_merge")?.as_slice() else {
        return Ok(false);
    };
    let n = pr["number"].as_u64().ok_or("unknown_merge")?;
    let detail = issues::api(&[&format!("repos/{repo}/pulls/{n}")])?;
    Ok(detail["number"] == n
        && detail["merged"] == true
        && detail["merge_commit_sha"] == head
        && detail["base"]["ref"] == policy["base"]
        && detail["base"]["repo"]["full_name"] == repo
        && detail["merged_by"]["type"] == "User"
        && policy["trusted_labelers"]
            .as_array()
            .is_some_and(|users| users.contains(&detail["merged_by"]["login"])))
}

pub(super) fn advance(old: &Value, policy: &Value, head: &str) -> Result<()> {
    let files = changes(old, policy, head)?;
    if files
        .iter()
        .any(|f| matches!(f["class"].as_str(), Some("review" | "ineligible")))
        || (files.iter().any(|f| f["class"] == "merged_only")
            && !trusted_merge(policy, old, head).unwrap_or(false))
    {
        return Err("rolling_policy_changed".into());
    }
    Ok(())
}

fn protected(file: &str) -> bool {
    file.to_ascii_lowercase().split('/').any(|name| {
        name.starts_with('.')
            || name.ends_with(".lock")
            || name.ends_with(".toml")
            || name.ends_with(".yaml")
            || name.ends_with(".yml")
            || name.ends_with(".json")
            || name.contains("makefile")
            || name.contains(".config.")
            || matches!(
                name,
                "agents.md"
                    | "claude.md"
                    | "contributing.md"
                    | "scripts"
                    | "hooks"
                    | "ci"
                    | "dockerfile"
                    | "build.rs"
                    | "go.mod"
                    | "go.sum"
                    | "setup.py"
                    | "requirements.txt"
                    | "pom.xml"
                    | "build.gradle"
            )
    })
}
