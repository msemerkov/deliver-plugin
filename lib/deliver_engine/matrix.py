"""Only a successful GREEN event can attest to requirement coverage."""
from collections import defaultdict
import json
from pathlib import Path
import re
import subprocess

from .workspace import DATA, evidence, safe, tree

INPUT = DATA / "matrix.json"
BINDING = ("flow_id", "spec_hash", "contract_hash")


def _ids(state):
    ids = []
    number = 0
    for name in state["config"]["specs"]:
        path = safe(name)
        if not path.is_file():
            continue
        for line in path.read_text().splitlines():
            match = re.match(r"^\s*(?:[-*]\s+)?([BU]\d+)\b", line)
            if match:
                ids.append(match[1])
            elif state["route"] == "light" and re.match(r"^(?:[-*]|\d+[.)])\s+\S", line):
                number += 1
                ids.append(f"P{number}")
    if not ids and state["route"] == "light":
        ids.append("P1")
    return ids


def template(state):
    ids = _ids(state)
    seen = set()
    for name in ids:
        if name in seen:
            raise ValueError("duplicate_requirement:" + name)
        seen.add(name)
    current = evidence(state, {})
    fmt = state["config"].get("regression", {}).get("format")
    if not fmt:
        fmt = "script" if state["spec_order"] == "tests-first" else "none"
    return dict(flow_id=state["flow_id"], spec_hash=current["spec_hash"],
                contract_hash=current["contract_hash"], format=fmt,
                requirements=[dict(id=name, tests=[]) for name in ids])


def _label(value, limit):
    return isinstance(value, str) and 0 < len(value) <= limit and value.isprintable() and value.strip() == value


def load(state):
    path = safe(str(INPUT))
    if not path.exists():
        return None
    doc = json.loads(path.read_text())
    base = template(state)
    if not isinstance(doc, dict) or doc.keys() != base.keys():
        raise ValueError("invalid_matrix")
    if any(doc[k] != base[k] or doc[k] != state[k] for k in BINDING):
        raise ValueError("stale_matrix")
    fmt = doc["format"]
    if (fmt not in ("pytest", "jest", "junit", "script", "none")
            or (base["format"] != "none" and fmt != base["format"])
            or (fmt == "script" and base["format"] != "script")):
        raise ValueError("invalid_matrix_format")
    rows = doc["requirements"]
    if not isinstance(rows, list):
        raise ValueError("invalid_matrix")
    seen = set()
    for row in rows:
        if (not isinstance(row, dict) or row.keys() - {"id", "tests", "gap"}
                or not _label(row.get("id"), 128) or row["id"] in seen
                or not isinstance(row.get("tests"), list)
                or not all(_label(t, 512) for t in row["tests"])
                or len(set(row["tests"])) != len(row["tests"])
                or ("gap" in row and not _label(row["gap"], 512))):
            raise ValueError("invalid_matrix_requirement")
        seen.add(row["id"])
    rows.extend(row for row in base["requirements"] if row["id"] not in seen)
    if not rows:
        raise ValueError("matrix_requirements_missing")
    return doc


def _outcomes(fmt, report, check, tests):
    if fmt == "script":
        # tests-first already verified the single assertion and file hash.
        return {check["test_id"]: "passed"}
    if fmt == "none" or not report or not tests:
        return None
    from . import regression
    matches = defaultdict(list)
    try:
        for name, status, _ in regression.rows(fmt, report, Path.cwd(), tests=tests):
            if not _label(name, 512):
                return None
            if status in ("pending", "disabled", "todo", "xfailed"):
                status = "skipped"
            if status not in ("passed", "failed", "skipped", "missing"):
                status = "unverified"
            matches[name].append(status)
    except regression.REPORT_ERRORS:
        return None
    return {name: values[0] if len(values) == 1 else "ambiguous" for name, values in matches.items()}


def evaluate(doc, report, check, tests):
    outcomes = _outcomes(doc["format"], report, check, tests)
    rows = []
    for item in doc["requirements"]:
        cases = [dict(id=name, status="unverified" if outcomes is None else outcomes.get(name, "missing"))
                 for name in item["tests"]]
        gaps = [case["status"] for case in cases if case["status"] != "passed"]
        covered = bool(cases) and not gaps and not item.get("gap")
        row = dict(id=item["id"], tests=cases, status="covered" if covered else "uncovered")
        if not covered:
            row["gap"] = item.get("gap") or (", ".join(dict.fromkeys(gaps)) if gaps else "no_tests")
        rows.append(row)
    return dict(format=doc["format"], requirements=rows, report_sha256=check.get("report_sha256"))


def project(state, *, summary=False):
    """Project the last GREEN from the journal, never a later edit of the input file."""
    green = next((e for e in reversed(state["journal"]) if e["type"] == "green"), None)
    proof = green and green.get("evidence", {})
    data = proof and proof.get("matrix")
    if not data or state["mode"] != "enforce":
        if summary:
            return None
        return dict(status="missing", covered=[], uncovered=_ids(state), requirements=[])
    revision = green["revision"]
    keys = ("snapshot", "spec_hash", "contract_hash")
    current = (proof.get("passed") is True and green["next_step"] == "review"
               and all(e["type"] in ("main_baseline", "review", "approve", "published", "ci", "sync_ci")
                       for e in state["journal"][revision+1:])
               and state["step"] in ("review", "gate_b", "publish", "ci", "done"))
    if current:
        try:
            live = evidence(state, tree())
            current = all(live[k] == proof[k] == state[k] for k in keys)
        except (ValueError, OSError, subprocess.SubprocessError):
            current = False
    if not current:
        return dict(status="stale", green_revision=revision, covered=[], uncovered=[], requirements=[])
    rows = data["requirements"]
    result = dict(status="current", green_revision=revision,
                  covered=[r["id"] for r in rows if r["status"] == "covered"],
                  uncovered=[r["id"] for r in rows if r["status"] == "uncovered"])
    if not summary:
        result.update(data, flow_id=state["flow_id"], **{k: proof[k] for k in keys})
    return result
