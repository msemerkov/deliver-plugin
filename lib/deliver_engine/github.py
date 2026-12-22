"""GitHub pull requests, labels and Actions evidence."""
import re

from . import ci, github_runs

CAPABILITIES = frozenset({"labels", "required_checks", "branch_rules", "actions",
                          "merge_status", "reconcile", "cancellation_grace"})


def lookup(state, api):
    rows = api("gh", "pr", "list", "--head", state["branch"], "--base", state["base"],
               "--state", "open", "--json", "number,headRefOid,isCrossRepository")
    if not isinstance(rows, list) or not all(isinstance(row, dict) and
                                             type(row.get("isCrossRepository")) is bool for row in rows):
        raise ValueError("invalid PR response")
    return [(row.get("number"), row.get("headRefOid")) for row in rows if not row["isCrossRepository"]]


def labels(number, sha, api):
    row = api("gh", "pr", "view", number, "--json", "headRefOid,labels")
    if row["headRefOid"] != sha:
        raise ValueError("PR head changed")
    return [label["name"] for label in row["labels"]]


def create(state, title, message, label_args, run):
    run("gh", "pr", "create", "--head", state["branch"], "--base", state["base"],
        "--title", title, "--body", message, *label_args)


def _status(check):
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


def _observation(state, checks, api):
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
        runs = api("gh", "run", "list", "--commit", sha, "--branch", state["branch"],
                    "--event", "pull_request", "--limit", "100", "--json",
                    "databaseId,workflowDatabaseId,number,attempt,headSha,headBranch,event,status,conclusion,createdAt,updatedAt")
        if not isinstance(runs, list) or len(runs) >= 100:
            raise ValueError("incomplete Actions run list")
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
        pr_checks = api("gh", "pr", "checks", str(state["mr_id"]), "--json", "name,state,link,workflow")
        if not isinstance(pr_checks, list):
            raise ValueError("invalid current PR checks")
    latest, superseded = github_runs.resolve(api, groups, visible, pr_checks)

    # Retain external checks, push workflows and jobs not covered by Actions metadata.
    other.extend(check for group in jobs.values() for check in group)
    results = {_status(c) for c in other}
    times = [c.get("completedAt") or c.get("createdAt") for c in other]
    ids = []
    current = list(other)
    failures = [c for c in other if _status(c) == "failed"]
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
        outcome = _status(summary)
        results.add(outcome)
        if outcome == "failed":
            failures.extend([c for c in details if _status(c) == "failed"] or [summary])
        times.append(run["updatedAt"])
    if named_jobs:
        # Include every active context, even a new external failure that
        # appeared between the PR rollup and the current checks query.
        for check in pr_checks:
            result = _status(check)
            results.add(result)
            if result == "failed":
                failures.append(check)
        if results <= {"success", "skipped"}:
            selected = {(github_runs.job_key(c), _status(c))
                        for c in current if c.get("workflowName")}
            active = {(github_runs.check_key(c), _status(c))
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
        ci.enforce(state, current, observation, api)
    if observation["status"] == "success" and times and all(times):
        observation["completed_at"] = max(times)
    return observation


def observe(state, api):
    sha, number = state["pushed_sha"], str(state["mr_id"])
    pr = api("gh", "pr", "view", number, "--json", "headRefOid,statusCheckRollup,state,mergedAt")
    if not isinstance(pr, dict) or pr.get("headRefOid") != sha:
        raise ValueError("PR head changed")
    checks = pr.get("statusCheckRollup")
    if not isinstance(checks, list):
        raise ValueError("invalid checks response")
    observation = _observation(state, checks, api)
    if pr.get("state"):
        observation["pr_status"] = pr["state"].lower()
        if pr["state"] == "MERGED":
            observation["merged_at"] = pr["mergedAt"]
    if observation.get("run_ids") and observation["status"] == "success":
        head = api("gh", "pr", "view", number, "--json", "headRefOid")
        if not isinstance(head, dict) or head.get("headRefOid") != sha:
            raise ValueError("PR head changed")
    return observation
