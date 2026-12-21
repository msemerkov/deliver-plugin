"""Resolve a concurrent Actions cancellation only with PR and scheduler evidence."""
import re


def job_key(check):
    return check.get("workflowName"), check.get("name"), check.get("detailsUrl")


def check_key(check):
    return check.get("workflow"), check.get("name"), check.get("link")


def concurrent_cancel(api, jobs):
    # Job names can be user-controlled, and lint/test may be canceled before
    # starting. Look for an explicit scheduler annotation on the canceled jobs.
    ids = set()
    for job in jobs:
        match = re.search(r"/job/(\d+)$", job["detailsUrl"])
        if match and job.get("conclusion") == "CANCELLED":
            ids.add(int(match[1]))
    for job_id in sorted(ids)[:5]:
        rows = api("gh", "api", f"repos/{{owner}}/{{repo}}/check-runs/{job_id}/annotations")
        if any(re.fullmatch(r"Canceling since a higher priority waiting request for .+ exists",
                            row.get("message", "").strip()) for row in rows):
            return True
    return False


def resolve(api, groups, visible, checks):
    """Pick the latest attempt, unless its concurrent sibling owns the active PR jobs."""
    active = {check_key(c) for c in checks}
    chosen, superseded = [], []
    for group in groups.values():
        ordered = sorted(group, key=lambda r: (int(r["number"]), int(r["attempt"])), reverse=True)
        last = ordered[0]
        if (len(ordered) > 1 and last["status"] == "completed" and last["conclusion"] == "cancelled"
                and last.get("createdAt") and last.get("attempt") == 1):
            prior = ordered[1]
            # Do not search back through history for any green build.
            loser = visible.get(int(last["databaseId"]), [])
            winner = visible.get(int(prior["databaseId"]), [])
            if (prior.get("createdAt") == last["createdAt"]
                    and prior["number"] != last["number"]
                    and prior.get("attempt") == 1 and loser and winner
                    and {c["name"] for c in loser} <= {c["name"] for c in winner}
                    and all(job_key(c) in active for c in winner)
                    and not any(job_key(c) in active for c in loser)
                    and concurrent_cancel(api, loser)):
                superseded.append(last["databaseId"])
                last = prior
        chosen.append(last)
    return chosen, sorted(superseded)
