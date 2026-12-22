"""GitHub read policy and CI evidence. No external writes."""
from datetime import datetime, timezone
import re
import subprocess
import time
from urllib.parse import quote

from .workspace import digest

RULE_QUERY = """query($owner:String!, $repo:String!, $number:Int!) {
  repository(owner:$owner, name:$repo) {
    pullRequest(number:$number) {
      headRefOid baseRefName
      baseRef { branchProtectionRule {
        requiresStatusChecks requiredStatusChecks { context app { databaseId } }
      } }
    }
  }
}"""


def validate_config(config):
    def name(x):
        return isinstance(x, str) and x and x.isprintable() and x.strip() == x

    names = config.get("required_checks", [])
    if not isinstance(names, list) or not all(map(name, names)) or len(set(names)) != len(names):
        raise ValueError("invalid_required_checks")
    signals = config.get("failure_checks", {})
    if not isinstance(signals, dict) or not all(
            name(k) and v in ("flaky", "code", "infrastructure") for k, v in signals.items()):
        raise ValueError("invalid_failure_checks")


def _temporary(exc):
    if isinstance(exc, subprocess.TimeoutExpired):
        return True
    if not isinstance(exc, subprocess.CalledProcessError):
        return False
    text = str(exc.stderr or "").lower()
    return bool(re.search(r"http (408|429|500|502|503|504)\b|connection reset by peer"
                          r"|i/o timeout|tls handshake timeout|temporary failure in name resolution"
                          r"|context deadline exceeded", text))


def read(run, args):
    # Only the read-only adapter can retry. Never retry a mutation or arbitrary GraphQL.
    allowed = (args[:3] in (("gh", "pr", "view"), ("gh", "pr", "checks"), ("gh", "pr", "list"), ("gh", "run", "list"))
               or (args[:3] == ("gh", "api", "graphql") and args[3:5] == ("-f", "query=" + RULE_QUERY))
               or (args[:2] == ("gh", "api") and len(args) == 3 and args[2].startswith("repos/")))
    for attempt in range(3):
        try:
            return run(*args)
        except ValueError as exc:
            # gh pr checks also uses nonzero exits for failed or pending checks.
            cause = exc.__cause__
            if (args[:3] == ("gh", "pr", "checks") and isinstance(cause, subprocess.CalledProcessError)
                    and cause.returncode in (1, 8) and (cause.stdout or "").lstrip().startswith("[")):
                return cause.stdout.strip()
            if not allowed or attempt == 2 or not _temporary(exc.__cause__):
                raise
            time.sleep(2**attempt)


def requirements(state, api):
    config = state.get("config", {})
    validate_config(config)
    required = set(config.get("required_checks", []))
    pinned = set()
    pr = api("gh", "api", "graphql", "-f", "query=" + RULE_QUERY,
             "-F", "owner={owner}", "-F", "repo={repo}", "-F", "number=" + str(state["mr_id"])
             )["data"]["repository"]["pullRequest"]
    if pr["headRefOid"] != state["pushed_sha"] or pr["baseRefName"] != state["base"]:
        raise ValueError("PR head or base changed")
    rule = pr["baseRef"]["branchProtectionRule"]
    if rule and rule["requiresStatusChecks"]:
        for item in rule["requiredStatusChecks"]:
            required.add(item["context"])
            if item["app"]:
                pinned.add((item["context"], item["app"]["databaseId"]))
    path = "repos/{owner}/{repo}/rules/branches/" + quote(state["base"], safe="")
    rules = api("gh", "api", path + "?per_page=100")
    if not isinstance(rules, list) or len(rules) >= 100:
        raise ValueError("incomplete GitHub branch rules")
    for rule in rules:
        if rule["type"] == "workflows":
            raise ValueError("required workflow rules need separate verification")
        if rule["type"] == "required_status_checks":
            for item in rule["parameters"]["required_status_checks"]:
                required.add(item["context"])
                if item.get("integration_id", -1) not in (-1, None):
                    pinned.add((item["context"], item["integration_id"]))
    return required, pinned


def enforce(state, checks, result, api):
    required, pinned = requirements(state, api)
    passed = {c.get("name") or c.get("context") for c in checks
              if c.get("state") == "SUCCESS" or
              (c.get("status") == "COMPLETED" and c.get("conclusion") == "SUCCESS")}
    missing = required - passed
    if pinned:
        path = "repos/{owner}/{repo}/commits/" + state["pushed_sha"] + "/check-runs?per_page=100"
        rows = api("gh", "api", path)["check_runs"]
        valid = {(row["name"], row["app"]["id"]) for row in rows
                 if row["head_sha"] == state["pushed_sha"] and row["conclusion"] == "success"}
        missing.update(name for name, app in pinned - valid)
    if missing:
        result.update(status="running", missing_checks=sorted(missing))
    elif not required and state.get("journal"):
        # Allow late scheduling when the repository declares no mandatory jobs.
        fingerprint = digest([state["pushed_sha"], sorted(
            (c.get("name") or c.get("context") or "", c.get("detailsUrl") or "",
             c.get("conclusion") or c.get("state") or "") for c in checks)])
        previous = state["journal"][-1]
        evidence = previous.get("evidence", {})
        if evidence.get("candidate") == fingerprint:
            since = datetime.fromisoformat(evidence["candidate_since"].replace("Z", "+00:00"))
            if (datetime.now(timezone.utc) - since).total_seconds() >= 15:
                return
        else:
            since = datetime.now(timezone.utc)
        result.update(status="running", candidate=fingerprint, candidate_since=since.isoformat())


def classify(state, failures):
    """Only explicit diagnostic checks and native startup errors establish a cause."""
    signals = state.get("config", {}).get("failure_checks", {})
    evidence = []
    kinds = set()
    for failure in failures:
        name = failure.get("name") or failure.get("context")
        conclusion = failure.get("conclusion") or failure.get("state")
        kind = "infrastructure" if conclusion == "STARTUP_FAILURE" else signals.get(name, "unknown")
        kinds.add(kind)
        evidence.append(dict(check=name, conclusion=conclusion, kind=kind))
    return dict(failure_kind=next(iter(kinds)) if len(kinds) == 1 else "unknown",
                failure_evidence=evidence)
