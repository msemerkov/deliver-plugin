"""Validate the exact report used for binding, findings and the review hash."""
import json


def _strings(items, *, nonempty=False):
    return isinstance(items, list) and all(isinstance(s, str) and (s or not nonempty) for s in items)


def valid_report(doc):
    """Match bin/validate-review-json.sh. Engine-specific bindings are checked separately."""
    if not isinstance(doc, dict) or not isinstance(doc.get("issues"), list):
        return False
    if any(not isinstance(doc.get(k, ""), str) for k in ("reviewer", "mode", "diff_base", "created_at")):
        return False
    if any(not _strings(doc.get(k, [])) for k in ("positive_notes", "merged_from")):
        return False
    objections = False
    for issue in doc["issues"]:
        if not isinstance(issue, dict):
            return False
        if not _strings([issue.get(k) for k in ("id", "summary", "source")], nonempty=True):
            return False
        if not _strings([issue.get(k) for k in ("location", "rule", "fix")]):
            return False
        if not _strings(issue.get("sources", []), nonempty=True):
            return False
        if issue.get("owner") not in ("implementer", "tester", "orchestrator"):
            return False
        severity = issue.get("severity")
        if severity not in ("BLOCKER", "MAJOR", "MINOR"):
            return False
        if "confidence" in issue or "deliver-correctness-reviewer" in (issue["source"], doc.get("reviewer")):
            if issue.get("confidence") not in ("CONFIRMED", "PLAUSIBLE"):
                return False
        if severity != "MINOR":
            if issue.get("confidence") == "PLAUSIBLE":
                return False
            objections = True
    return doc.get("verdict") == ("OBJECTIONS" if objections else "NO_OBJECTIONS")


def _invalid_constant(value):
    raise ValueError(value)


def read_report(path):
    if path.is_file():
        try:
            doc = json.loads(path.read_text(encoding="utf-8"), parse_constant=_invalid_constant)
            # Python accepts lone escaped surrogates, which are not Unicode scalars.
            json.dumps(doc, ensure_ascii=False, allow_nan=False).encode("utf-8")
            if valid_report(doc):
                return doc
        except (ValueError, RecursionError):
            pass
    raise ValueError("missing_or_invalid_report:" + str(path))
