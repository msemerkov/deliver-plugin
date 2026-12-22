"""GitLab merge request and pipeline evidence, read through glab."""
import re
from urllib.parse import urlencode

from . import ci

CAPABILITIES = frozenset({"labels", "required_checks", "pipeline_jobs"})
PROJECT = "projects/:fullpath"
PAGE_SIZE = 100
MAX_PAGES = 10


def lookup(state, api):
    query = urlencode(dict(state="opened", source_branch=state["branch"], target_branch=state["base"]))
    rows = api("glab", "api", f"{PROJECT}/merge_requests?{query}")
    if not isinstance(rows, list):
        raise ValueError("invalid MR response")
    candidates = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("source_project_id") or not row.get("target_project_id"):
            raise ValueError("invalid MR project")
        if row["source_project_id"] == row["target_project_id"]:
            candidates.append((row.get("iid"), row.get("sha")))
    return candidates


def labels(number, sha, api):
    row = api("glab", "api", f"{PROJECT}/merge_requests/{number}")
    if row["sha"] != sha:
        raise ValueError("MR head changed")
    return row["labels"]


def create(state, title, message, label_args, run):
    run("glab", "mr", "create", "--source-branch", state["branch"],
        "--target-branch", state["base"], "--title", title, "--description", message, "--yes", *label_args)


def _pages(api, path, kind):
    """Bound polling and reject repeated pages or partially decoded responses."""
    seen = set()
    separator = "&" if "?" in path else "?"
    for page in range(1, MAX_PAGES + 1):
        url = f"{path}{separator}per_page={PAGE_SIZE}&page={page}"
        rows = api("glab", "api", url)
        if not isinstance(rows, list) or len(rows) > PAGE_SIZE:
            raise ValueError(f"invalid {kind} response")
        for row in rows:
            number = row.get("id") if isinstance(row, dict) else None
            if type(number) is not int or number <= 0 or number in seen:
                raise ValueError(f"invalid or duplicate {kind} id")
            seen.add(number)
            yield row
        if len(rows) < PAGE_SIZE:
            return
    raise ValueError(f"incomplete {kind} list")


def _latest(api, path, sha):
    latest = None
    for row in _pages(api, path + "/pipelines", "pipeline"):
        if (not isinstance(row.get("sha"), str) or not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", row["sha"])
                or not isinstance(row.get("status"), str) or not row["status"]):
            raise ValueError("invalid pipeline response")
        if row["sha"] == sha and (latest is None or row["id"] > latest[0]):
            latest = row["id"], row["status"]
    return latest


def _required_jobs(api, pipeline, sha, required):
    # GitLab drops superseded attempts. All remaining jobs of the same name count.
    path = f"{PROJECT}/pipelines/{pipeline}/jobs?include_retried=false"
    missing = set(required)
    unsuccessful = set()
    ids = []
    failed = False
    for job in _pages(api, path, "job"):
        parent, commit = job.get("pipeline"), job.get("commit")
        name, status = job.get("name"), job.get("status")
        if (not isinstance(parent, dict) or type(parent.get("id")) is not int
                or parent["id"] != pipeline or parent.get("sha") != sha
                or not isinstance(commit, dict) or commit.get("id") != sha
                or not isinstance(name, str) or not name or not isinstance(status, str) or not status):
            raise ValueError("invalid or stale pipeline job")
        if name in required:
            missing.discard(name)
            ids.append(job["id"])
            if status != "success":
                unsuccessful.add(name)
                failed |= status == "failed"
    if missing or unsuccessful:
        return dict(status="failed" if failed else "running", missing_checks=sorted(missing | unsuccessful))
    return dict(status="success", job_ids=sorted(ids))


def observe(state, api):
    sha = state["pushed_sha"]
    path = f'{PROJECT}/merge_requests/{state["mr_id"]}'
    config = state.get("config", {})
    ci.validate_config(config)
    required = set(config.get("required_checks", []))
    latest = _latest(api, path, sha)
    result = dict(status="running")
    if latest:
        pipeline, status = latest
        if status in ("success", "failed", "manual", "canceled", "skipped"):
            result["status"] = status
        if status == "success" and required:
            result = _required_jobs(api, pipeline, sha, required)
            if result["status"] == "success":
                # A job can be retried without changing the pipeline ID.
                if _required_jobs(api, pipeline, sha, required) != result:
                    raise ValueError("required jobs changed")
        # A newer pipeline for the same SHA can appear during the last jobs
        # page. Check after both reads, even when the MR omits head_pipeline.
        if result["status"] == "success" and _latest(api, path, sha) != latest:
            raise ValueError("MR pipeline changed")
        result["pipeline_id"] = pipeline
    mr = api("glab", "api", path)
    if not isinstance(mr, dict) or mr.get("sha") != sha:
        raise ValueError("MR head changed")
    if mr.get("target_branch") != state["base"]:
        raise ValueError("MR base changed")
    if result["status"] == "success" and "head_pipeline" in mr:
        head = mr["head_pipeline"]
        if (not isinstance(head, dict) or head.get("id") != result["pipeline_id"]
                or head.get("sha") != sha or head.get("status") != "success"):
            raise ValueError("MR pipeline changed")
    if result["status"] == "failed":
        result.update(failure_kind="unknown", failure_evidence=[])
    return result
