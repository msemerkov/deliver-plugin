"""Read-only workflow projections shared by next and event responses."""
from . import core, guidance, instructions, workspace


def actions(s):
    """Offer the same actions to a resumed orchestrator and the interactive CLI."""
    result = dict(expected=core.expected(s))
    if s["mode"] == "enforce":
        result["evidence"] = "deliver-engine evidence"
        if s["step"] == "gate_b":
            from .gate_evidence import blockers
            problems = blockers(s)
            if problems:
                result["expected"].remove("approve")
                result.update(reason="incomplete_gate_evidence", evidence_blockers=problems)
        elif workspace.can_review_main(s):
            try:
                if workspace.checkout(s["main"]) != s["main_before"]:
                    result["evidence_blockers"] = ["main_confirmation_required"]
            except (ValueError, OSError):
                result["evidence_blockers"] = ["workspace_unavailable"]
        problems = result.get("evidence_blockers", [])
        if problems in (["main_confirmation_required"], ["workspace_unavailable"]) and workspace.can_review_main(s):
            # CI observation and cancellation remain available without a baseline change.
            result.update(reason=problems[0], expected=[k for k in result["expected"] if k in ("abort", "ci")])
        note = guidance.current(s, problems)
        if note:
            result["diagnostic"] = note
    return result


def optional_failures(s):
    records = s.get("last_checks", {})
    return [item["id"] for item in s.get("local_checks", [])
            if not item["required"] and item["id"] in records
            and records[item["id"]].get("reason") != "passed"]


def view(s, *, status=None):
    result = _view(s, status=status)
    result["instructions"] = instructions.orchestrator(s, result)
    return result


def _view(s, *, status=None):
    keys = ("flow_id", "revision", "mode", "host", "step", "route", "class", "spec_order",
            "snapshot", "spec_hash", "diff_base", "cycles", "owners", "legacy_step",
            "plugin_version", "pr_status", "merged_at", "delivery_status", "failure_kind", "previous_ci", "ci_status", "divergences", "mr_id", "pushed_sha", "publication", "reason", "gates", "last_checks")
    result = {k: s[k] for k in keys if k in s}
    if any(row["type"] == "green" for row in s["journal"]):
        from . import matrix
        trace = matrix.project(s, summary=True)
        if trace:
            result["matrix"] = trace
    # State serialization sorts object keys. Keep the approved execution order.
    optional = optional_failures(s)
    if optional:
        result["optional_failures"] = optional
    result["reports"] = {}
    result["reason"] = s.get("reason", "awaiting_operator" if s["step"] in core.GATES else "ok")
    result.update(actions(s))
    if status is None and "task_budget" in s["config"]:
        from . import budget
        status = budget.report(s)
    if status:
        result["task_budget"] = status
        if status["paused"]:
            result.update(reason="task_budget_paused", expected=["abort"], reports={},
                          decision="refresh usage, extend-budget or abort", diagnostic=guidance.pause(status))
            from .gate_evidence import clean
            return clean(result)
    if result.get("evidence_blockers") and result["reason"] in ("main_confirmation_required", "workspace_unavailable"):
        return result
    if s["revision"] == 0 and "local_checks" in s and "diagnostic" not in result:
        result["local_checks"] = s["local_checks"]
    if s["step"] in ("review", "spec_review"):
        from . import checks
        result["reports"] = checks.reports(s)
        result["report_fields"] = {k: s[k] for k in ("flow_id", "revision", "snapshot", "spec_hash", "diff_base")}
    if s["step"] == "gate_b":
        if result.get("evidence_blockers"):
            from .gate_evidence import clean
            return clean(result)
        from . import diagnostics
        result["analysis"] = diagnostics.analyze(s)
    if s["journal"][-1]["type"] in ("ci", "sync_ci"):
        last = s["journal"][-1].get("evidence", {})
        result.update({k: last[k] for k in ("missing_checks", "failure_evidence", "candidate_since") if k in last})
    if s["step"] == "gate_b" and s["config"].get("auto_publish"):
        from . import publish
        result["publication_plan"] = publish.plan(s)
    if s["step"] == "publish":
        from .actions import chat_authorized
        result["auto_publish"] = chat_authorized(s)
    if s["step"] in core.GATES:
        from . import decisions
        replies = decisions.choices(s)
        if replies:
            result.update(chat_replies=replies, reason="awaiting_chat_decision")
            result.update(chat_binding=decisions.chat_binding(s), chat_prompts=decisions.prompts(s))
    if "diagnostic" in result:
        from .gate_evidence import clean
        return clean(result)
    return result
