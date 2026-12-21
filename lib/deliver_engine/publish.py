"""Publication protocol. Caller holds the flow lock and grants authority.

Each mutating call has a persisted intent. An unresolved intent may only be
completed by observing the expected postcondition, never by blindly retrying.
"""
import hashlib
import json
import re
import subprocess
from urllib.parse import urlencode

from . import ci, github_runs


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _run(*args):
    try:
        return subprocess.run(args, text=True, capture_output=True, check=True,
                              timeout=90, stdin=subprocess.DEVNULL).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        # gh pr checks also uses nonzero exits for failed or pending checks.
        if (args[:3] == ("gh", "pr", "checks") and isinstance(exc, subprocess.CalledProcessError)
                and exc.returncode in (1, 8) and (exc.stdout or "").lstrip().startswith("[")):
            return exc.stdout.strip()
        raise ValueError(f"{args[0]} {args[1]} failed; verify remote state") from exc


def _api(*args):
    return json.loads(ci.read(_run, args))


def _git(*args):
    return _run("git", *args)


def _remote(branch):
    ref = "refs/heads/" + branch
    line = _git("ls-remote", "--refs", "origin", ref)
    if not line:
        return None
    cols = line.split()
    _require(len(cols) == 2 and cols[1] == ref, "ambiguous remote branch")
    return cols[0]


def _forge(state):
    forge = state["forge"]
    _require(forge in ("github", "gitlab"), "unsupported forge")
    return forge


def _lookup(state, sha):
    branch, base = state["branch"], state["base"]
    if _forge(state) == "github":
        rows = _api("gh", "pr", "list", "--head", branch, "--base", base,
                    "--state", "open", "--json", "number,headRefOid,isCrossRepository")
        _require(isinstance(rows, list), "invalid PR response")
        candidates = [(row.get("number"), row.get("headRefOid")) for row in rows
                      if row.get("isCrossRepository") is False]
    else:
        query = urlencode(dict(state="opened", source_branch=branch, target_branch=base))
        rows = _api("glab", "api", "projects/:fullpath/merge_requests?" + query)
        _require(isinstance(rows, list), "invalid MR response")
        candidates = [(row.get("iid"), row.get("sha")) for row in rows
                      if row.get("source_project_id") == row.get("target_project_id")]
    if not candidates:
        return None
    _require(len(candidates) == 1, "ambiguous pull requests")
    number, head = candidates[0]
    _require(head == sha and str(number).isdigit(), "request head mismatch")
    return str(number)


_PATHS = (".", ":(exclude,glob)[.]agents/deliver/**", ":(exclude,glob)[.]agents/worktrees/**",
          ":(exclude,glob)[.]claude/worktrees/**")


def _check_local(state):
    _require(state["step"] == "publish", "publication not authorized at current step")
    approval = state["approvals"].get("gate_b", {})
    _require(state["gates"].get("gate_b") == "approved"
             and all(approval.get(key) == state[key]
                     for key in ("snapshot", "spec_hash", "diff_base", "flow_id")),
             "missing or obsolete Gate B")
    _require(_git("branch", "--show-current") == state["branch"] != state["base"],
             "wrong branch")
    _forge(state)


def origin_hash():
    origin = _git("remote", "get-url", "--push", "--all", "origin")
    _require(origin and "\n" not in origin and origin == _git("remote", "get-url", "origin"),
             "publication requires a single matching fetch and push URL")
    return hashlib.sha256(origin.encode()).hexdigest()


def plan(state):
    return dict(forge=_forge(state), origin_hash=origin_hash(), branch=state["branch"],
                base=state["base"], message=state["config"]["message"],
                labels=state["config"].get("labels", []))


def _check_labels(state, number, sha):
    wanted = state["config"].get("labels", [])
    if not wanted:
        return
    if state["forge"] == "github":
        row = _api("gh", "pr", "view", number, "--json", "headRefOid,labels")
        _require(row["headRefOid"] == sha, "PR head changed")
        actual = [label["name"] for label in row["labels"]]
    else:
        row = _api("glab", "api", "projects/:fullpath/merge_requests/" + number)
        _require(row["sha"] == sha, "MR head changed")
        actual = row["labels"]
    _require(isinstance(actual, list) and set(wanted).issubset(actual), "missing request labels")


def verify(state, sha, mr_id):
    """Read-only check of an operator's publication in the current worktree."""
    _check_local(state)
    _require(_git("rev-parse", "HEAD") == sha == _remote(state["branch"]),
             "local and remote commits differ")
    _require(not _git("status", "--porcelain", "--untracked-files=all", "--", *_PATHS),
             "unpublished changes remain")
    number = _lookup(state, sha)
    _require(number and number == str(mr_id), "unexpected request")
    _check_labels(state, number, sha)
    return {"pushed_sha": sha, "mr_id": number}


def reconcile(state, save, snapshot):
    """Publish once. save() durably persists state['publication'] under the flow lock."""
    _check_local(state)
    branch, base = state["branch"], state["base"]
    message = state["config"].get("message")
    _require(isinstance(message, str) and message.strip(), "empty publication message")
    labels = state["config"].get("labels", [])
    binding = [state["flow_id"], state["snapshot"], branch, base, state["forge"], origin_hash()]
    pub = state.setdefault("publication", {})
    _require(pub.get("binding", binding) == binding, "publication binding changed")
    pub["binding"] = binding

    def check():
        _check_local(state)
        _require(snapshot() == state["snapshot"], "approved snapshot changed")

    check()
    head = _git("rev-parse", "HEAD")
    if "parent" not in pub:
        _require(head == state.get("before", {}).get("head", head), "unexpected local commit")
        _require(not _git("diff", "--cached", "--name-only", "--", ".agents/deliver",
                          ".agents/worktrees", ".claude/worktrees"), "private files staged")
        _git("add", "-A", "--", *_PATHS)
        tree = _git("write-tree")
        _require(tree != _git("rev-parse", "HEAD^{tree}"), "no changes to commit")
        check()
        pub.update(parent=head, tree=tree, intent="commit")
        save()
        check()
        _require(_git("write-tree") == tree, "index changed")
        _git("commit", "-m", message)
        head = _git("rev-parse", "HEAD")

    _require(head == pub.get("commit", head)
             and _git("show", "-s", "--format=%P", head) == pub["parent"]
             and _git("rev-parse", "HEAD^{tree}") == pub["tree"],
             "commit not confirmed; inspect local history")
    if "commit" not in pub:
        pub.update(commit=head, intent=None)
        save()
    check()
    if _remote(branch) != head:
        _require(not pub.get("intent") and not pub.get("pushed"),
                 "push not confirmed; inspect origin before retry")
        pub["intent"] = "push"
        save()
        check()
        _git("push", "origin", head + ":refs/heads/" + branch)
        _require(_remote(branch) == head, "push not visible")
    if "pushed" not in pub:
        pub.update(pushed=head, intent=None)
        save()

    check()
    number = _lookup(state, head)
    if not number:
        _require(not pub.get("intent") and not pub.get("mr_id"),
                 "request creation not confirmed; inspect forge")
        pub["intent"] = "request"
        save()
        check()
        title = message.strip().splitlines()[0]
        label_args = ["--label", ",".join(labels)] if labels else []
        if state["forge"] == "github":
            _run("gh", "pr", "create", "--head", branch, "--base", base,
                 "--title", title, "--body", message, *label_args)
        else:
            _run("glab", "mr", "create", "--source-branch", branch,
                 "--target-branch", base, "--title", title, "--description", message, "--yes", *label_args)
        number = _lookup(state, head)
    _require(number and number == pub.get("mr_id", number), "request not confirmed")
    pub.update(mr_id=number, intent=None)
    save()
    check()
    return verify(state, head, number)


def _github_status(check):
    if check.get("state"):
        value = check["state"]
    elif check.get("status") == "COMPLETED":
        value = check.get("conclusion")
    else:
        return "running"
    return {
        "SUCCESS": "success", "FAILURE": "failed", "ERROR": "failed",
        "STARTUP_FAILURE": "failed", "TIMED_OUT": "failed", "CANCELLED": "canceled", "ACTION_REQUIRED": "manual",
        "SKIPPED": "skipped", "NEUTRAL": "skipped",
    }.get(value, "running")


def _github_observation(state, checks):
    """Replace superseded pull_request jobs only when Actions identifies their runs."""
    sha = state["pushed_sha"]
    jobs, other = {}, []
    for check in checks:
        match = re.search(r"/actions/runs/(\d+)(?:/|$)", check.get("detailsUrl") or "")
        if match and check.get("workflowName"):
            jobs.setdefault(int(match[1]), []).append(check)
        else:
            other.append(check)

    groups = {}
    visible = dict(jobs)
    if jobs:
        runs = _api("gh", "run", "list", "--commit", sha, "--branch", state["branch"],
                    "--event", "pull_request", "--limit", "100", "--json",
                    "databaseId,workflowDatabaseId,number,attempt,headSha,headBranch,event,status,conclusion,createdAt,updatedAt")
        _require(isinstance(runs, list) and len(runs) < 100, "incomplete Actions run list")
        for run in runs:
            if (run["headSha"] != sha or run["headBranch"] != state["branch"]
                    or run["event"] != "pull_request"):
                continue
            workflow = int(run["workflowDatabaseId"])
            run_id = int(run["databaseId"])
            jobs.pop(run_id, None)
            groups.setdefault(workflow, []).append(run)

    pr_checks = []
    named_jobs = any(c.get("name") for group in visible.values() for c in group)
    if named_jobs:
        pr_checks = _api("gh", "pr", "checks", str(state["mr_id"]), "--json", "name,state,link,workflow")
        _require(isinstance(pr_checks, list), "invalid current PR checks")
    latest, superseded = github_runs.resolve(_api, groups, visible, pr_checks)

    # Retain external checks, push workflows and jobs not covered by Actions metadata.
    other.extend(check for group in jobs.values() for check in group)
    results = {_github_status(c) for c in other}
    times = [c.get("completedAt") or c.get("createdAt") for c in other]
    ids = []
    current = list(other)
    failures = [c for c in other if _github_status(c) == "failed"]
    for run in latest:
        if int(run["databaseId"]) not in visible:
            # The run list may lead the PR rollup. Never use an unattached
            # run as proof of success for this PR.
            results.add("running")
            continue
        ids.append(run["databaseId"])
        details = visible[int(run["databaseId"])]
        current.extend(details)
        summary = dict(status=run["status"].upper(), conclusion=(run["conclusion"] or "").upper())
        outcome = _github_status(summary)
        results.add(outcome)
        if outcome == "failed":
            failures.extend([c for c in details if _github_status(c) == "failed"] or [summary])
        times.append(run["updatedAt"])
    if named_jobs:
        # Include every active context, even a new external failure that
        # appeared between the PR rollup and the current checks query.
        for check in pr_checks:
            result = _github_status(check)
            results.add(result)
            if result == "failed":
                failures.append(check)
        if results <= {"success", "skipped"}:
            selected = {(github_runs.job_key(c), _github_status(c))
                        for c in current if c.get("workflowName")}
            active = {(github_runs.check_key(c), _github_status(c))
                      for c in pr_checks if c.get("workflow")}
            if selected != active or not selected:
                results.add("running")
    status = next((value for value in ("failed", "manual", "running", "canceled", "success", "skipped")
                   if value in results), "running")
    observation = dict(status=status)
    if superseded:
        observation["superseded_run_ids"] = superseded
    if ids:
        observation["run_ids"] = sorted(ids)
    if status == "failed":
        observation.update(ci.classify(state, failures))
    if status == "success":
        ci.enforce(state, current, observation, _api)
    if observation["status"] == "success" and times and all(times):
        observation["completed_at"] = max(times)
    return observation


def observe(state):
    """One bounded observation, with no transition on uncertain or stale evidence."""
    sha, number = state["pushed_sha"], str(state["mr_id"])
    _require(number.isdigit() and re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", sha),
             "invalid publication reference")
    if _forge(state) == "github":
        pr = _api("gh", "pr", "view", number, "--json", "headRefOid,statusCheckRollup,state,mergedAt")
        _require(isinstance(pr, dict) and pr.get("headRefOid") == sha, "PR head changed")
        checks = pr.get("statusCheckRollup")
        _require(isinstance(checks, list), "invalid checks response")
        observation = _github_observation(state, checks)
        if pr.get("state"):
            observation["pr_status"] = pr["state"].lower()
            if pr["state"] == "MERGED":
                observation["merged_at"] = pr["mergedAt"]
        if observation.get("run_ids") and observation["status"] == "success":
            head = _api("gh", "pr", "view", number, "--json", "headRefOid")
            _require(head.get("headRefOid") == sha, "PR head changed")
        return observation
    status = _gitlab_status(sha, number)
    if status == "failed":
        return dict(status=status, failure_kind="unknown", failure_evidence=[])
    return dict(status=status)


def poll(state):
    return observe(state)["status"]


def _gitlab_status(sha, number):
    path = "projects/:fullpath/merge_requests/" + number
    pipelines = _api("glab", "api", path + "/pipelines")
    _require(isinstance(pipelines, list), "invalid pipeline response")
    mr = _api("glab", "api", path)
    _require(isinstance(mr, dict) and mr.get("sha") == sha, "MR head changed")
    matching = [p for p in pipelines if p.get("sha") == sha]
    if not matching:
        return "running"
    status = max(matching, key=lambda p: int(p["id"])).get("status")
    if status in ("success", "failed", "manual", "canceled", "skipped"):
        return status
    return "running"
