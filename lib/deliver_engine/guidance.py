"""Read-only recovery hints. Never derive instructions from log text or argv."""
from . import check_logs

EVIDENCE = "deliver-engine evidence"
CHECKS = {
    "expected_failure_missing": "Check the target ID, assertion marker and runner report. Reproduce the intended assertion failure on the original code.",
    "target_not_passed": "Verify discovery and a passing target in the full test report before retrying GREEN.",
    "command_start_failed": "Check the configured executable and environment before retrying the check.",
    "command_timeout": "Inspect the partial log and resolve the timeout before retrying the check.",
}
DRIFT = {
    "main_confirmation_required", "main_preview_changed",
    "new_intake_required", "outside_scope", "main_checkout_changed", "HEAD_or_index_changed", "stale_snapshot",
    "stale_evidence", "stale_binding", "stale_base", "stale_spec_hash", "stale_spec",
    "stale_contract", "changed_during_action", "changed_during_publication",
    "published_worktree_changed", "publication_plan_changed", "stale_publication_plan",
}
PROOF = {"incomplete_gate_evidence", "red_required", "regression_mismatch"}


def _note(reason, action, hint, evidence=EVIDENCE, **fields):
    return dict(reason=reason, next_action=action, hint=hint, evidence=evidence, **fields)


def pause(status):
    reached = status["reached"]
    missing = sorted(set(status["unavailable"]).intersection(status["limits"]))
    fields = dict(reached=reached, unavailable=missing, evidence="deliver-engine next")
    if missing:
        issue = status["usage_issue"] or "missing_cost"
        if issue == "resume_required":
            return _note(issue, "resume", "Bind the current session before refreshing task usage.", **fields)
        return _note(issue, "refresh_usage",
                     "Refresh the usage sample for all bound sessions and check next again.", **fields)
    return _note("budget_limit_reached", "extend-budget",
                 "Ask the operator to raise the reached limits with extend-budget or abort the flow.", **fields)


def _drift(reason):
    if reason in ("main_confirmation_required", "main_preview_changed"):
        return _note(reason, "review-main",
                     "Preserve edits. Read the current flow and revision with next. Ask the operator to verify "
                     "the new snapshot in a terminal with deliver-engine review-main --flow FLOW --rev REV.")
    if reason == "new_intake_required":
        return _note(reason, "evidence", "The light plan changed. Verify the original plan and request new intake before adopting changes.")
    return _note(reason, "evidence",
                 "Compare the worktree, HEAD and index with the recorded snapshot. Preserve edits and verify the scope before retrying.")


def _attempt(reason, step, revision, attempt, red_exit):
    if reason in CHECKS:
        hint = CHECKS[reason]
        if red_exit == 0:
            hint = "The runner exited successfully. Check discovery and reproduce the intended assertion failure on the original code."
        elif red_exit == 1:
            hint = "Exit 1 did not prove the target assertion. Check the target, marker and report for setup or import errors."
        elif red_exit is not None:
            hint = "RED requires exit 1 and a verified assertion. Inspect the runner log for skips or execution failures."
        note = _note(reason, step, hint)
        if red_exit is not None:
            note["exit"] = red_exit
    elif reason in DRIFT:
        note = _drift(reason)
    elif reason in PROOF:
        note = _note(reason, "evidence", "Compare the recorded RED and GREEN proofs before retrying.")
    else:
        return None
    note.update(revision=revision, attempt=attempt)
    return note


def rejected(error):
    from . import budget
    if isinstance(error, budget.Paused):
        return pause(error.status)
    if isinstance(error, check_logs.Rejected):
        return _attempt(error.reason, error.step, error.revision, error.attempt, error.red_exit)
    if isinstance(error, ValueError):
        reason = str(error).partition(":")[0]
        if reason == "main_checkout_isolation_unavailable":
            return _note(reason, "check_host_permissions",
                         "Deliver cannot verify worktree-only writes for every host tool. "
                         "If detection after a write is sufficient, explicitly select strict before intake.",
                         evidence="docs/hosts.md#worktree-write-isolation")
        if reason in DRIFT:
            return _drift(reason)
        if reason in PROOF:
            return _note(reason, "evidence", "Inspect the recorded checks and review bindings before retrying.")


def missing_ci():
    return _note("missing_checks", "ci",
                 "Check scheduling and required jobs for the published SHA. Poll CI again after the jobs report success.")


def current(state, blockers=()):
    """Only the active revision may supply a recovery hint."""
    if state["mode"] != "enforce":
        return None
    step = state["step"]
    if "main_confirmation_required" in blockers:
        return _drift("main_confirmation_required")
    if "workspace_unavailable" in blockers:
        return _drift("workspace_unavailable")
    if step == "gate_b" and blockers:
        for code in ("new_intake_required", "HEAD_or_index_changed", "outside_scope"):
            if code in blockers:
                return _drift(code)
        if state.get("publication"):
            return _note("publication_requires_reconciliation", "evidence",
                         "Verify the existing publication before taking any further action.")
        reason = next((code for code in blockers if code in DRIFT), "incomplete_gate_evidence")
        return _note(reason, "invalidate",
                     "Review the evidence and preserve edits. Invalidate the outdated review and repeat checks before approval.")
    if step == "ci":
        row = state["journal"][-1]
        if row["type"] in ("ci", "sync_ci") and row.get("evidence", {}).get("missing_checks"):
            return missing_ci()
    if step in ("red", "green"):
        latest = check_logs.latest_rejection(state)
        if latest:
            return _attempt(latest["reason"], step, state["revision"], latest["attempt"], latest["red_exit"])
