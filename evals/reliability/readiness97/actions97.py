"""Read-only Actions observation. Publication and transport are independent adapters."""
from datetime import datetime
import json
import math
import re

import delivery97
from delivery97 import require, encode
import repository97

WORKFLOW = ".github/workflows/pilot97.yml"
CHECK = "pilot97-check"
REPOSITORY_ID = repository97.REPOSITORY_ID


def positive(value):
    return type(value) is int and value > 0


def one(page, field):
    count, rows = page.get("total_count"), page.get(field)
    require(type(count) is int and isinstance(rows,list) and count == len(rows) <= 1,
            "ambiguous or incomplete Actions page")
    require(not rows or isinstance(rows[0],dict), "invalid Actions row")
    return rows[0] if rows else None


def run_key(run, ref):
    require(positive(run.get("id")) and positive(run.get("workflow_id"))
            and positive(run.get("run_attempt")) and run["run_attempt"] == 1
            and run.get("event") == "pull_request" and run.get("path") == WORKFLOW
            and run.get("name") == "Pilot 97" and run.get("head_branch") == ref["branch"]
            and run.get("head_sha") == ref["head"], "unexpected workflow run")
    for field in ("repository","head_repository"):
        repo = run.get(field)
        require(isinstance(repo,dict) and repo.get("id") == REPOSITORY_ID
                and repo.get("full_name") == repository97.REPO, "foreign repository")
    prs = run.get("pull_requests")
    require(isinstance(prs,list) and len(prs)==1 and isinstance(prs[0],dict)
            and positive(prs[0].get("number")) and prs[0]["number"] == ref["number"],
            "wrong pull request")
    for side, branch, sha in (("head",ref["branch"],ref["head"]),("base","main",ref["base"])):
        link = prs[0].get(side)
        require(isinstance(link,dict) and link.get("ref")==branch and link.get("sha")==sha
                and isinstance(link.get("repo"),dict) and link["repo"].get("id")==REPOSITORY_ID,
                "wrong PR revision")
    return dict(publication=ref, workflow=run["workflow_id"],run=run["id"],attempt=1)


def job_key(job, run):
    require(positive(job.get("id")) and positive(job.get("run_id"))
            and job["run_id"] == run["id"] and positive(job.get("run_attempt"))
            and job["run_attempt"] == 1 and job.get("name") == CHECK
            and job.get("head_sha") == run["head_sha"], "wrong job")
    return dict(job=job["id"], check=CHECK)


def duration(job):
    def utc(key):
        value = job.get(key)
        require(isinstance(value,str) and re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z",value),
            "missing or invalid CI timestamp")
        return datetime.fromisoformat(value[:-1]+"+00:00")
    seconds = (utc("completed_at")-utc("started_at")).total_seconds()
    require(seconds > 0, "unknown CI duration")
    return math.ceil(seconds)


def completed(item):
    if item.get("status") == "completed":
        require(isinstance(item.get("conclusion"),str) and item["conclusion"], "unknown conclusion")
        return True
    require(item.get("status") in ("requested","waiting","pending","queued","in_progress")
            and item.get("conclusion") is None, "invalid pending state")
    return False


def pin(attempt, name, data):
    raw = attempt.read(name)
    if raw is None:
        attempt.save(name,data)
    require(attempt.read(name)==encode(data), "CI evidence changed: "+name)


def publication(attempt):
    raw = attempt.read("result")
    require(raw is not None, "missing publication receipt")
    current = attempt.confirm(json.loads(raw)["marker"])
    require(raw == encode(current), "publication changed")
    return current


def sample(attempt, api, ref):
    run = one(api.runs(ref["branch"],ref["head"]),"workflow_runs")
    if run is None:
        require(attempt.read("run") is None, "run disappeared")
        return None
    key = run_key(run,ref)
    pin(attempt,"run",key)
    terminal = completed(run)
    job = one(api.jobs(key["run"],1),"jobs")
    if job is None:
        require(not terminal and attempt.read("job") is None, "missing required job")
        return None
    key.update(job_key(job,run))
    pin(attempt,"job",key)
    if job.get("started_at") is not None:
        pin(attempt,"job-start",dict(key, started_at=job["started_at"]))
    else:
        require(attempt.read("job-start") is None, "lost job start")
    if not completed(job):
        require(attempt.read("job-complete") is None, "job regressed")
        require(not terminal, "completed run with unfinished job")
        return None
    details = dict(key, started_at=job["started_at"], completed_at=job["completed_at"],
                   seconds=duration(job), conclusion=job["conclusion"])
    pin(attempt,"job-complete",details)
    if not terminal:
        return dict(details,status="waiting")
    success = job["conclusion"] == run["conclusion"] == "success"
    return dict(details,run_conclusion=run["conclusion"],status="success" if success else "failed")


def observe(candidate, forge, api, book, checkpoint=lambda point:None):
    """Resume observation only. Neither publication nor a rerun is reachable here."""
    require(candidate.journal is not None, "independent controller journal required")
    with delivery97.exclusive(candidate.journal), book.mutex:
        book.check()
        attempt = delivery97.Attempt(candidate,forge)
        try:
            candidate.check()
            ref = publication(attempt)
            require(positive(api.number) and api.number == ref["number"], "wrong API pull request")
            chain = ("run","job","job-start","job-complete","ci-observed","ci-result")
            present = [attempt.read(name) is not None for name in chain]
            require(present == sorted(present, reverse=True), "incomplete CI journal")
            pair = int(candidate.binding.pair)
            require(str(pair) not in book.data["ci"] or present[3], "lost job receipt")
            result = sample(attempt,api,ref)
            if result is None:
                require(not present[3], "completed job regressed")
                require(publication(attempt)==ref, "publication changed while waiting")
                candidate.check()
                return dict(status="waiting")
            terminal = result["status"] != "waiting"
            if terminal:
                pin(attempt,"ci-observed",result)
            else:
                require(not present[4], "completed run regressed")
            checkpoint("observed")
            book.ci(pair,str(result["job"]),result["seconds"])
            checkpoint("charged")
            if terminal:
                require(result == sample(attempt,api,ref), "first attempt changed")
            candidate.check()
            require(publication(attempt)==ref, "head or PR changed during CI")
            if terminal:
                require(attempt.read("ci-observed")==encode(result), "lost CI receipt")
                pin(attempt,"ci-result",result)
            book.check()
            return result
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
            if book.failed:
                raise
            book.reject("CI observation unsafe: "+str(exc))
