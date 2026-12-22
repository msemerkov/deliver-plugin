"""Read-only Gate B projection over the authoritative journal and local artifacts."""
import re

from . import check_logs, core, diagnostics, local_checks, matrix, publish
from .workspace import EXCLUDE, digest, evidence, git, inspect, under

# Keep commands, raw logs, free-form report extras and remote URLs out of this view.
SENSITIVE_KEY = r"(?:password|passwd|secret|token|api[_-]?key|authorization|credential|private[_ -]?key|cookie|access[_-]?key)"
SECRET = re.compile(
    rf"""{SENSITIVE_KEY}["']?\s*[:=]|--[\w-]*{SENSITIVE_KEY}["']?\s+"""
    r"|-----BEGIN .*PRIVATE KEY|bearer\s+|://[^/\s]+@|gh[pousr]_|github_pat_|glpat-|sk-[\w-]{12,}|AKIA[A-Z0-9]{16}",
    re.IGNORECASE,
)
ISSUE = ("id", "severity", "owner", "location", "rule", "summary", "fix", "source", "sources", "confidence")
CHECK = ("exit", "reason", "required", "sha256", "report_sha256", "test_id", "test_hash", "test_sha256")
REVIEW = ("reviewers", "reports_hash", "verdict", "issues", "deviations")


def clean(value):
    if isinstance(value, str):
        return "[redacted]" if SECRET.search(value) else value
    if isinstance(value, list):
        return [clean(v) for v in value]
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()}
    return value


def select(record, keys):
    return {k: record[k] for k in keys if k in record}


def findings(docs):
    issues = [select(issue, ISSUE) for doc in docs for issue in doc["issues"]]
    return clean(issues)


def _plan(s):
    if s["config"].get("auto_publish"):
        return dict(publish.plan(s), mode="auto")
    return dict(mode="operator", forge=s["forge"], branch=s["branch"], base=s["base"],
                labels=s["config"].get("labels", []))


def _files(s):
    tracked = git("diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", s["diff_base"], "--")
    others = git("ls-files", "-z", "--others", "--exclude-standard")
    return sorted(p for p in set((tracked + others).split("\0")) if p and not under(p, EXCLUDE))


def seal(s, event):
    """Called after label selection, before appending the review event."""
    green = s["journal"][-1]
    event.update(changed_files=_files(s), green_hash=digest(green["evidence"]),
                 plan_hash=digest(_plan(s)), review_hash=digest(select(event, REVIEW)))


def blockers(s, now=None):
    if s["step"] != "gate_b":
        return ["not_at_gate_b"]
    errors = []
    try:
        now = now or inspect(s)
        if now != s["before"]:
            errors.append("stale_snapshot")
        binding = evidence(s, now["files"])
        if any(s[k] != binding[k] for k in ("snapshot", "contract_hash", "spec_hash")):
            errors.append("stale_binding")
    except (ValueError, OSError):
        return ["workspace_unavailable"]
    if len(s["journal"]) < 3:
        return errors + ["missing_review"]
    prior, last = s["journal"][-2:]
    green, review = (row.get("evidence", {}) for row in (prior, last))
    for row, kind, proof in ((prior, "green", green), (last, "review", review)):
        if (row["type"] != kind or row["source"] != "engine"
                or any(proof.get(k) != v for k, v in binding.items())):
            errors.append("stale_" + kind)
    if (review.get("reviewers") != core.reviewers(dict(s, step="review"))
            or review.get("verdict") != "NO_OBJECTIONS" or not review.get("reports_hash")
            or not isinstance(review.get("issues"), list)
            or review.get("review_hash") != digest(select(review, REVIEW))):
        errors.append("missing_review")
    try:
        if review.get("plan_hash") != digest(_plan(s)):
            errors.append("stale_publication_plan")
        if review.get("changed_files") != _files(s):
            errors.append("stale_changed_files")
    except (ValueError, OSError):
        errors.append("plan_or_diff_unavailable")
    checks = green.get("checks", {})
    if (green.get("passed") is not True or review.get("green_hash") != digest(green)
            or checks != s.get("last_checks")):
        errors.append("invalid_green")
    for item in local_checks.confirmed(s):
        name = item["id"]
        record = checks.get(name, {})
        if item["required"]:
            if record.get("reason") != "passed" or record.get("exit") != 0:
                errors.append("missing_check:" + name)
            elif not check_logs.valid_artifacts(record):
                errors.append("invalid_artifact:" + name)
    if s["spec_order"] == "tests-first":
        red = s.get("red_evidence", {})
        if (not check_logs.valid_artifacts(red) or red.get("reason") != "expected_failure"
                or any(not red.get(k) or red[k] != checks.get("test", {}).get(k)
                       for k in ("test_id", "test_hash", "test_sha256", "test_path"))):
            errors.append("invalid_red")
    return errors


def actions(s):
    """Offer the same actions to a resumed orchestrator and the interactive CLI."""
    result = dict(expected=core.expected(s))
    if s["mode"] == "enforce":
        result["evidence"] = "deliver-engine evidence"
        if s["step"] == "gate_b":
            problems = blockers(s)
            if problems:
                result["expected"].remove("approve")
                result.update(reason="incomplete_gate_evidence", evidence_blockers=problems)
    return result


def require(s, now):
    problems = blockers(s, now)
    if problems:
        raise ValueError("incomplete_gate_evidence:" + ",".join(problems))


def optional_failures(s):
    records = s.get("last_checks", {})
    return [item["id"] for item in s.get("local_checks", [])
            if not item["required"] and item["id"] in records
            and records[item["id"]].get("reason") != "passed"]


def project(s):
    reviews = [dict(revision=row["revision"], **select(row["evidence"], REVIEW))
               for row in s["journal"] if row["type"] in ("review", "spec_review") and "evidence" in row]
    last = next((row for row in reversed(s["journal"]) if row["type"] == "review"), {})
    review = last.get("evidence", {})
    analysis = diagnostics.analyze(s)
    try:
        plan = _plan(s)
    except ValueError:
        plan = {"mode": "unavailable"}
    result = select(s, ("flow_id", "step", "revision", "snapshot", "diff_base", "spec_hash", "contract_hash"))
    records = s.get("last_checks", {})
    files = review.get("changed_files", [])
    if s["step"] == "review":
        files = _files(s)
    result.update(blockers=blockers(s), changed_files=files,
                  review_revision=last.get("revision"), reviewed_snapshot=review.get("snapshot"),
                  red=select(s.get("red_evidence", {}), CHECK),
                  optional_failures=optional_failures(s),
                  checks={k: select(v, CHECK) for k, v in records.items()}, attempts=list(check_logs.history(s)),
                  matrix=matrix.project(s), reviews=reviews, review=select(review, REVIEW) or None,
                  deviations=[note for row in reviews for note in row.get("deviations", [])],
                  publication_plan=plan, warnings=analysis["warnings"], missing_local_count=len(analysis["missing_local"]),
                  required_checks=analysis["required_checks"])
    return clean(result)
