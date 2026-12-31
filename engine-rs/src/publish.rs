//! Under engine.lock, persist each intent before issuing the corresponding write.
//! Recovery may only acknowledge an observed result, never replay an uncertain write.
use crate::{
    canonical::digest,
    chat, ci, context, event, gate, github, guards, runner,
    state::{self, field},
    storage, transition, workspace, Result,
};
use serde_json::{json, Value};
use std::time::Duration;

const PATHS: [&str; 4] = [
    ".",
    ":(exclude,glob)[.]agents/deliver/**",
    ":(exclude,glob)[.]agents/worktrees/**",
    ":(exclude,glob)[.]claude/worktrees/**",
];

fn run(args: &[&str]) -> Result<String> {
    let _grant = if matches!(
        args,
        ["git", "commit" | "push" | "add", ..] | ["gh", "pr", "create", ..]
    ) {
        crate::ready::write_lock()?
    } else {
        None
    };
    let failed = || format!("{} {} failed; verify remote state", args[0], args[1]);
    let cmd = runner::remote_command(args);
    let (out, _) = runner::separate(cmd, Duration::from_secs(90)).map_err(|_| failed())?;
    if out.code != Some(0) {
        return Err(failed());
    }
    Ok(std::str::from_utf8(&out.data)
        .map_err(|_| failed())?
        .trim()
        .to_owned())
}
fn git(args: &[&str]) -> Result<String> {
    run(&[&["git"][..], args].concat())
}
pub(crate) fn fetch_commit(sha: &str) -> Result<()> {
    git(&[
        "fetch",
        "--no-tags",
        "--no-write-fetch-head",
        "--no-recurse-submodules",
        "--no-auto-maintenance",
        "--refmap=",
        "origin",
        sha,
    ])?;
    Ok(())
}
pub fn remote(branch: &str) -> Result<String> {
    let name = format!("refs/heads/{branch}");
    let line = git(&["ls-remote", "--refs", "origin", &name])?;
    if line.is_empty() {
        return Ok(line);
    }
    match line.split_whitespace().collect::<Vec<_>>().as_slice() {
        [sha, r] if *r == name => Ok(sha.to_string()),
        _ => Err("ambiguous remote branch".into()),
    }
}
fn lookup(s: &Value, head: &str) -> Result<Option<String>> {
    let branch = field(s, "branch")?;
    let base = field(s, "base")?;
    let gh = s["forge"] == "github";
    let rows = if gh {
        ci::read(&[
            "gh",
            "pr",
            "list",
            "--head",
            branch,
            "--base",
            base,
            "--state",
            "open",
            "--json",
            "number,headRefOid,isCrossRepository",
        ])?
    } else {
        let path = format!(
            "projects/:fullpath/merge_requests?state=opened&source_branch={}&target_branch={}",
            github::encode(branch),
            github::encode(base)
        );
        ci::read(&["glab", "api", &path])?
    };
    let mut selected = None;
    for row in rows.as_array().ok_or(if gh {
        "invalid PR response"
    } else {
        "invalid MR response"
    })? {
        if gh {
            if row["isCrossRepository"]
                .as_bool()
                .ok_or("invalid PR response")?
            {
                continue;
            }
        } else {
            let project = |key: &str| {
                row[key]
                    .as_u64()
                    .filter(|v| *v > 0)
                    .ok_or("invalid MR project")
            };
            if project("source_project_id")? != project("target_project_id")? {
                continue;
            }
        }
        if selected.replace(row).is_some() {
            return Err("ambiguous pull requests".into());
        }
    }
    let Some(row) = selected else { return Ok(None) };
    let n = &row[if gh { "number" } else { "iid" }];
    let id = n
        .as_str()
        .map(str::to_owned)
        .unwrap_or_else(|| n.to_string());
    if row[if gh { "headRefOid" } else { "sha" }] != head
        || id.is_empty()
        || !id.bytes().all(|c| c.is_ascii_digit())
    {
        return Err("request head mismatch".into());
    }
    Ok(Some(id))
}
fn labels(s: &Value) -> Result<Vec<&str>> {
    match s["config"].get("labels") {
        None => Ok(vec![]),
        Some(items) => items
            .as_array()
            .ok_or("invalid_labels")?
            .iter()
            .map(|v| v.as_str().ok_or("invalid_labels".into()))
            .collect(),
    }
}
fn create(s: &Value, message: &str) -> Result<()> {
    let title = message
        .trim()
        .lines()
        .next()
        .ok_or("empty publication message")?;
    let branch = field(s, "branch")?;
    let base = field(s, "base")?;
    let mut args = if s["forge"] == "github" {
        vec![
            "gh", "pr", "create", "--head", branch, "--base", base, "--title", title, "--body",
            message,
        ]
    } else {
        vec![
            "glab",
            "mr",
            "create",
            "--source-branch",
            branch,
            "--target-branch",
            base,
            "--title",
            title,
            "--description",
            message,
            "--yes",
        ]
    };
    let names = labels(s)?.join(",");
    if !names.is_empty() {
        args.extend(["--label", &names])
    }
    // The last ls-remote can still return the old server's answer after a switch.
    ci::verify_origin(s)?;
    run(&args)?;
    Ok(())
}
fn local(s: &Value) -> Result<()> {
    if s["branch"] == s["base"] || git(&["branch", "--show-current"])? != s["branch"] {
        return Err("wrong branch".into());
    }
    if !matches!(s["forge"].as_str(), Some("github" | "gitlab")) {
        return Err("unsupported forge".into());
    }
    Ok(())
}
fn verify(s: &Value, head: &str, id: &str) -> Result<()> {
    local(s)?;
    if git(&["rev-parse", "HEAD"])? != head || remote(field(s, "branch")?)? != head {
        return Err("local and remote commits differ".into());
    }
    if !git(&[
        &["status", "--porcelain", "--untracked-files=all", "--"][..],
        &PATHS,
    ]
    .concat())?
    .is_empty()
    {
        return Err("unpublished changes remain".into());
    }
    if lookup(s, head)?.as_deref() != Some(id) {
        return Err("unexpected request".into());
    }
    if s.get("claim").is_some() {
        return github::verify_claim_pr(s, id, head, &mut ci::read);
    }
    let wanted = labels(s)?;
    if wanted.is_empty() {
        return Ok(());
    }
    let gh = s["forge"] == "github";
    let row = if gh {
        ci::read(&["gh", "pr", "view", id, "--json", "headRefOid,labels"])?
    } else {
        ci::read(&[
            "glab",
            "api",
            &format!("projects/:fullpath/merge_requests/{id}"),
        ])?
    };
    if row[if gh { "headRefOid" } else { "sha" }] != head {
        return Err(if gh {
            "PR head changed"
        } else {
            "MR head changed"
        }
        .into());
    }
    let actual = row["labels"].as_array().ok_or("missing request labels")?;
    if !wanted.iter().all(|name| {
        actual
            .iter()
            .any(|v| if gh { v["name"] == *name } else { v == name })
    }) {
        return Err("missing request labels".into());
    }
    Ok(())
}

fn unchanged(stamp: &str) -> Result<()> {
    if digest(&state::load(false)?) != stamp {
        return Err("stale_revision".into());
    }
    Ok(())
}
pub(crate) fn save(s: &mut Value, stamp: &mut String, patch: Value) -> Result<()> {
    s["publication"]
        .as_object_mut()
        .ok_or("invalid_publication")?
        .extend(patch.as_object().unwrap().clone());
    state::validate(s)?;
    let next = digest(s);
    s["checksum"] = json!(next);
    storage::atomic_checked(crate::ready::state_path(), s, || unchanged(stamp))?;
    s.as_object_mut().unwrap().remove("checksum");
    *stamp = next;
    Ok(())
}
fn check(s: &Value, e: &Value, stamp: &str) -> Result<()> {
    unchanged(stamp)?;
    local(s)?;
    crate::ready::recheck(s)?;
    if e["authorization"] == "chat_gate_b" && !chat::authorized(s)? {
        return Err("publication_plan_changed".into());
    }
    ci::verify_origin(s)?;
    let proof = workspace::evidence(s, &workspace::inspect(s)?)?;
    if proof.as_object().unwrap().iter().any(|(k, v)| e[k] != *v) {
        return Err("changed_during_publication".into());
    }
    Ok(())
}
// Verify unfiltered blob bytes as well as paths. A clean filter, an ignored
// file, or a staged change must not substitute a different tree after review.
fn reviewed_tree(s: &Value, tree: &str) -> Result<()> {
    use std::os::unix::fs::PermissionsExt;
    let base = field(s, "diff_base")?;
    let files = gate::git(&[
        "diff",
        "--no-ext-diff",
        "--no-renames",
        "--name-only",
        "-z",
        base,
        tree,
        "--",
    ])?;
    let paths = files
        .split_terminator('\0')
        .collect::<std::collections::BTreeSet<_>>();
    if json!(paths) != gate::files(s)? {
        return Err("unexpected_commit_paths".into());
    }
    for path in paths {
        let staged = gate::git(&["ls-tree", "-z", tree, "--", path])?;
        let file = workspace::safe_relative(path)?;
        match file.symlink_metadata() {
            Err(e) if e.kind() == std::io::ErrorKind::NotFound && staged.is_empty() => continue,
            Ok(m) if m.is_file() => {
                let mode = if m.permissions().mode() & 0o111 != 0 {
                    "100755"
                } else {
                    "100644"
                };
                let blob = gate::git(&["hash-object", "--no-filters", "--", path])?;
                if staged == format!("{mode} blob {blob}\t{path}\0") {
                    continue;
                }
            }
            _ => (),
        }
        return Err("unreviewed_blob".into());
    }
    Ok(())
}

fn reconcile(
    s: &mut Value,
    e: &Value,
    stamp: &mut String,
    origin: &str,
) -> Result<(String, String)> {
    local(s)?;
    let message = field(&s["config"], "message")?.to_owned();
    if message.trim().is_empty() {
        return Err("empty publication message".into());
    }
    let branch = field(s, "branch")?.to_owned();
    let binding = json!([
        s["flow_id"],
        s["snapshot"],
        branch,
        s["base"],
        s["forge"],
        origin
    ]);
    if s.get("publication").is_none() {
        s["publication"] = json!({})
    }
    if !s["publication"].is_object()
        || s["publication"]
            .get("binding")
            .is_some_and(|b| *b != binding)
    {
        return Err("publication binding changed".into());
    }
    s["publication"]["binding"] = binding;
    check(s, e, stamp)?;
    let mut head = git(&["rev-parse", "HEAD"])?;
    if s["publication"].get("parent").is_none() {
        if !s["publication"]["intent"].is_null() {
            return Err("publication_requires_reconciliation".into());
        }
        if s["before"]["head"] != head {
            return Err("unexpected local commit".into());
        }
        if !git(&[
            "diff",
            "--cached",
            "--name-only",
            "--",
            ".agents/deliver",
            ".agents/worktrees",
            ".claude/worktrees",
        ])?
        .is_empty()
        {
            return Err("private files staged".into());
        }
        git(&[&["add", "-A", "--"][..], &PATHS].concat())?;
        let tree = git(&["write-tree"])?;
        if tree == git(&["rev-parse", "HEAD^{tree}"])? {
            return Err("no changes to commit".into());
        }
        check(s, e, stamp)?;
        save(
            s,
            stamp,
            json!({"parent":head,"tree":tree,"intent":"commit"}),
        )?;
        check(s, e, stamp)?;
        if git(&["write-tree"])? != tree || git(&["rev-parse", "HEAD"])? != head {
            return Err("index changed".into());
        }
        if s.get("claim").is_some() {
            reviewed_tree(s, &tree)?
        }
        git(&["commit", "-m", &message])?;
        head = git(&["rev-parse", "HEAD"])?;
    }
    if s["publication"].get("commit").is_some_and(|c| *c != head)
        || s["publication"]["parent"] != git(&["show", "-s", "--format=%P", &head])?
        || s["publication"]["tree"] != git(&["rev-parse", "HEAD^{tree}"])?
    {
        return Err("commit not confirmed; inspect local history".into());
    }
    if s.get("claim").is_some()
        && gate::git(&["show", "-s", "--format=%B", &head])?.trim_end() != message.trim_end()
    {
        return Err("unexpected_commit_message".into());
    }
    if s["publication"].get("commit").is_none() {
        save(s, stamp, json!({"commit":head,"intent":null}))?
    }
    check(s, e, stamp)?;
    let upstream = remote(&branch)?;
    let claimed = s.get("claim").is_some();
    if claimed
        && upstream == head
        && s["publication"]["intent"] != "push"
        && s["publication"]["pushed"] != head
    {
        return Err("unexpected_remote_head".into());
    }
    if upstream != head {
        if !s["publication"]["intent"].is_null() || !s["publication"]["pushed"].is_null() {
            return Err("push not confirmed; inspect origin before retry".into());
        }
        if claimed {
            // Only create an absent ref or advance the exact parent of a
            // reviewed follow-up. A lease alone would allow a non-fast-forward.
            if s.get("mr_id").is_some() || s.get("pushed_sha").is_some() {
                if upstream != field(s, "pushed_sha")? || upstream != s["publication"]["parent"] {
                    return Err("unexpected_remote_head".into());
                }
                github::verify_claim_pr(s, field(s, "mr_id")?, &upstream, &mut ci::read)?;
            } else if !upstream.is_empty() {
                return Err("unexpected_remote_head".into());
            }
        }
        save(s, stamp, json!({"intent":"push"}))?;
        check(s, e, stamp)?;
        ci::verify_origin(s)?;
        let target = format!("{head}:refs/heads/{branch}");
        if claimed {
            let lease = format!("--force-with-lease=refs/heads/{branch}:{upstream}");
            git(&[
                "push",
                "origin",
                &target,
                "--no-follow-tags",
                "--no-recurse-submodules",
                &lease,
            ])?;
        } else {
            git(&["push", "origin", &target])?;
        }
        if remote(&branch)? != head {
            return Err("push not visible".into());
        }
    }
    if s["publication"].get("pushed").is_none() {
        save(s, stamp, json!({"pushed":head,"intent":null}))?
    }
    check(s, e, stamp)?;
    let mut number = lookup(s, &head)?;
    if s.get("claim").is_some()
        && s.get("mr_id").is_some()
        && s["mr_id"].as_str() != number.as_deref()
    {
        return Err("existing_request_changed".into());
    }
    if number.is_none() {
        if !s["publication"]["intent"].is_null() || !s["publication"]["mr_id"].is_null() {
            return Err("request creation not confirmed; inspect forge".into());
        }
        save(s, stamp, json!({"intent":"request"}))?;
        check(s, e, stamp)?;
        if remote(&branch)? != head {
            return Err("push not visible".into());
        }
        create(s, &message)?;
        number = lookup(s, &head)?;
    }
    let id = number
        .filter(|id| s["publication"].get("mr_id").is_none_or(|v| v == id))
        .ok_or("request not confirmed")?;
    save(s, stamp, json!({"mr_id":id,"intent":null}))?;
    check(s, e, stamp)?;
    verify(s, &head, &id)?;
    Ok((head, id))
}
pub fn execute(
    s: &mut Value,
    req: &Value,
    stamp: &mut String,
    note: &mut Option<Value>,
) -> Result<Value> {
    if s["step"] != "publish" {
        return Err("unexpected_event".into());
    }
    let now = workspace::inspect(s)?;
    let mut e = workspace::evidence(s, &now)?;
    e["type"] = json!("published");
    guards::authorize(s, &e)?;
    ci::verify_origin(s)?;
    let (head, id) = if let Some(id) = req["mr_id"].as_str().filter(|v| !v.is_empty()) {
        let head = field(&now, "head")?;
        if s.get("ci_origin").is_none() {
            s["ci_origin"] = json!(gate::origin_hash()?);
        }
        verify(s, head, id)?;
        (head.to_owned(), id.to_owned())
    } else {
        if s["config"]["message"].as_str().is_none_or(str::is_empty) {
            return Err("publication_message_required".into());
        }
        // The first terminal approval has no persisted publication binding yet.
        // Keep the pre-prompt destination through the checkpoint and all writes.
        let origin = gate::origin_hash()?;
        if s.get("claim").is_some() {
            crate::ready::recheck(s)?;
            e["authorization"] = json!("policy");
        } else if chat::authorized(s)? {
            e["authorization"] = json!("chat_gate_b")
        } else if req["command"] == "ship" {
            return Err("chat_publication_not_authorized".into());
        } else {
            event::confirm(s, "published")?
        }
        unchanged(stamp)?;
        if gate::origin_hash()? != origin {
            return Err("publication_origin_changed".into());
        }
        context::checkpoint(s, crate::ready::state_path(), note, stamp)?;
        reconcile(s, &e, stamp, &origin)?
    };
    let after = workspace::inspect(s)?;
    if after["head"] != head
        || workspace::evidence(s, &after)?
            .as_object()
            .unwrap()
            .iter()
            .any(|(k, v)| e[k] != *v)
    {
        return Err("changed_during_action".into());
    }
    ci::verify_origin(s)?;
    e["pushed_sha"] = json!(head);
    e["mr_id"] = json!(id);
    transition::apply(s, "publish", "published", &e)?;
    if s["forge"] == "github" {
        s["pr_status"] = json!("open");
        s.as_object_mut().unwrap().remove("merged_at");
    }
    s["before"] = after;
    Ok(e)
}
