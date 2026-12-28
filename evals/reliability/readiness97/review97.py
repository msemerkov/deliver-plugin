"""Private single-writer bridge for correctness review of pilot 97 fixtures."""
import json
import os
import re
import stat

import batch97
import gate97
import prepare97
import repository97
import roles97
import suite97


ROLE = "deliver-correctness-reviewer"
FIELDS = ("flow_id", "revision", "snapshot", "spec_hash", "diff_base")
ISSUE = set("id severity owner location rule summary fix source confidence".split())


def decode(raw, request):
    if type(raw) is not bytes or len(raw) > batch97.LIMIT:
        raise ValueError("missing or oversized review")
    report = json.loads(raw.decode("utf-8"), object_pairs_hook=roles97.unique)
    if (type(report) is not dict or set(report) != {*request, "verdict", "issues"}
            or any(type(report[k]) is not type(v) or report[k] != v for k, v in request.items())
            or type(report["issues"]) is not list):
        raise ValueError("incomplete or foreign review")
    seen = set()
    objections = False
    for issue in report["issues"]:
        if (type(issue) is not dict or set(issue) != ISSUE
                or any(type(v) is not str or not v.strip() or "\0" in v for v in issue.values())
                or issue["source"] != ROLE or issue["id"] in seen
                or issue["severity"] not in ("BLOCKER", "MAJOR", "MINOR")
                or issue["owner"] not in ("tester", "implementer", "orchestrator")
                or issue["confidence"] not in ("CONFIRMED", "PLAUSIBLE")
                or (issue["severity"] != "MINOR" and issue["confidence"] != "CONFIRMED")):
            raise ValueError("invalid review issue")
        seen.add(issue["id"])
        objections |= issue["severity"] != "MINOR"
    if report["verdict"] != ("OBJECTIONS" if objections else "NO_OBJECTIONS"):
        raise ValueError("inconsistent verdict")
    return report["verdict"], report["issues"]


def capture(work, pair, arm, view):
    state = gate97.read(work)
    product = f"deliver_engine/{prepare97.PAIRS[pair][0]}.py"
    test = f"test_{pair}.py"
    fields = {k: state[k] for k in FIELDS if k in state}
    flow, rev = state["flow_id"], state["revision"]
    name = f".agents/deliver/reports/{flow}-{rev}-{ROLE}.json"
    if (not re.fullmatch(r"[a-zA-Z0-9_-]+", flow) or type(rev) is not int or rev < 1
            or state["step"] != "review" or state["branch"] != f"pilot97/{pair}-{arm}"
            or state["route"] != {"light":"light", "full":"spec"}[arm]
            or state["config"]["product"] != [product] or state["config"]["tests"] != [test]
            or state["diff_base"] != repository97.BASE
            or view.get("reports") != {ROLE:name}
            or gate97.digest(view.get("report_fields")) != gate97.digest(fields)):
        raise ValueError("wrong review assignment")
    files = state["before"]["files"]
    if gate97.digest(files) != state["snapshot"]:
        raise ValueError("invalid engine snapshot")
    baseline = batch97.snapshot(work, suite97.MODULES + ["checks.py", test])
    for path, data in baseline:
        if (not data or files.get(path) != "420:" + batch97.digest(data)
                or stat.S_IMODE((work/path).stat().st_mode) != 0o644):
            raise ValueError("changed review input")
    doc = "plan.md" if arm == "light" else "spec.md"
    brief = batch97.read(work, ".agents/deliver/" + doc)
    if not brief:
        raise ValueError("missing review brief")
    request = dict(reviewer=ROLE, binding=gate97.digest([state, batch97.digest(brief)]))
    return request, fields, name, dict(baseline, **{doc:brief})


def collect(work, pair, arm, view, respond):
    request, fields, name, files = capture(work, pair, arm, view)
    verdict, issues = decode(respond(request.copy(), files), request)
    if capture(work, pair, arm, view)[0] != request:
        raise ValueError("stale review")
    report = dict(fields, reviewer=ROLE, verdict=verdict, issues=issues)
    data = json.dumps(report, ensure_ascii=False).encode()
    dest = work/name
    dest.parent.mkdir(mode=0o700, exist_ok=True)
    if dest.parent.resolve(strict=True) != dest.parent:
        raise ValueError("redirected report directory")
    # Never replace an existing decision or follow a pre-positioned report link.
    with os.fdopen(os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    batch97.sync_dir(dest.parent)
    return report
