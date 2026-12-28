"""Read-only release checks for the exact revision in the upstream repository."""
import argparse
import json
import re
import subprocess

REPO = "msemerkov/deliver-plugin"
RUNNERS = ("macos-15", "ubuntu-24.04-arm", "ubuntu-24.04")
JOBS = {
    *(f"Required Rust / {runner}" for runner in RUNNERS),
    *(f"Integration / installation / {runner}" for runner in RUNNERS),
    "Integration / signed update",
    "Integration / Rust and pinned 2.8",
    "Reference / Python 2.8 / macos-15",
    "Reference / Python 2.8 / ubuntu-24.04",
    "Experiments / offline archive",
}


def api(path):
    return json.loads(subprocess.check_output(
        ["gh", "api", "--hostname", "github.com", f"repos/{REPO}/{path}"], timeout=45))


def diagnosis(job):
    steps = job.get("steps") or []
    failed = [s["name"] for s in steps if s.get("conclusion") == "failure"]
    if failed:
        return "failed step: " + ", ".join(failed)
    if not job.get("runner_name") and not steps:
        if job["status"] in ("queued", "waiting", "pending"):
            return "waiting, no runner assigned"
        if job.get("conclusion") in ("cancelled", "timed_out"):
            return "stopped before runner assignment, cause unknown"
    if job.get("conclusion") == "success":
        if job["status"] != "completed" or not steps:
            return "incomplete job evidence"
        if any(s.get("conclusion") != "success" for s in steps):
            return "incomplete steps"
        return "ok"
    return job.get("conclusion") or job["status"]


def check(run_id, sha, fetch=api, *, performance=False):
    workflow = "performance" if performance else "engine"
    jobs_required = ({*(f"Measure / {r}" for r in RUNNERS), "Validate paired results"}
                     if performance else JOBS)
    if not re.fullmatch("[0-9a-f]{40}", sha) or type(run_id) is not int or run_id < 1:
        raise ValueError("expected full commit and positive run ID")
    path = f"actions/runs/{run_id}"
    run = fetch(path)
    if (run["id"] != run_id or run["head_sha"] != sha
            or run["path"] != f".github/workflows/{workflow}.yml"
            or run["event"] not in ("push", "workflow_dispatch")
            or run["head_repository"]["full_name"] != REPO):
        raise ValueError("unexpected workflow, origin or commit")
    data = fetch(path + "/jobs?filter=latest&per_page=100")
    jobs = data["jobs"]
    if (len(jobs) != data["total_count"] or len(jobs) != len({j["name"] for j in jobs})
            or any(j["run_id"] != run_id or j["head_sha"] != sha for j in jobs)):
        raise ValueError("incomplete or ambiguous job list")
    result = {j["name"]: diagnosis(j) for j in jobs}
    for name in jobs_required - result.keys():
        result[name] = "missing"
    passed = (run["status"] == "completed" and run["conclusion"] == "success"
              and all(value == "ok" for value in result.values()))
    if passed:
        latest = fetch(path)
        if any(latest[key] != run[key] for key in ("run_attempt", "status", "conclusion", "head_sha")):
            raise ValueError("run changed during check")
    return passed, result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=int)
    parser.add_argument("sha")
    args = parser.parse_args()
    ok, report = check(args.run, args.sha)
    print(json.dumps(report, indent=2, sort_keys=True))
    raise SystemExit(0 if ok else 1)
