"""Small, revision-bound workflows for the orchestrator. No role or gate decisions."""
import re
import subprocess
from typing import NamedTuple

from . import check_logs, core, guidance, store
from .workspace import DATA, changed, evidence, guard, inspect


def _validate(s, now):
    current = evidence(s, now["files"])
    if s["step"] == "publish":
        core.authorize_publication(s, current)
    else:
        guard(s, now, "read_only")
        if any(s.get(k) != v for k, v in current.items() if k != "base"):
            raise ValueError("stale_evidence")


def preflight(s):
    from .views import view
    from . import budget
    status = budget.require(s, persist=False)
    _validate(s, inspect(s))
    return view(s, status=status)


def _git(s, now):
    # inspect() already compared main HEAD, index, tracked and untracked files
    # to the initial snapshot. Existing dirty main files remain untouched.
    return dict(main_unchanged=True, main_branch=s["main_before"]["branch"],
                branch=now["branch"], head=now["head"],
                changed_since_event=changed(s["before"]["files"], now["files"]))


def _checked(s, now=None):
    if now is None:
        now = inspect(s)
    if s["step"] in ("implement", "tests", "red", "spike", "spec", "contract"):
        # Permit pending edits only inside the current writer's scope.
        baseline = s
        if s["step"] == "spec" and next(store.transitions(s))["step"] == "gate_spike":
            baseline = dict(s, before=dict(s["before"], files=s["initial_files"]))
        guard(baseline, now, s["step"])
    else:
        _validate(s, now)
    return _git(s, now)


def git_check():
    with store.lock():
        s = store.load(store.STATE)
        return dict(flow_id=s["flow_id"], revision=s["revision"], step=s["step"], git=_checked(s))


class Run(NamedTuple):
    flow: str
    rev: int
    id: str
    polls: int = 120
    shadow: bool = False


def run(args: Run):
    """Stop at a decision, review or writer. Never invoke a publisher."""
    from . import actions, workflow
    if args.shadow or not 1 <= args.polls <= 240 or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", args.id):
        raise ValueError("invalid_run_options")
    with store.lock():
        s = store.load(store.STATE)
        if s["flow_id"] != args.flow:
            raise ValueError("invalid_flow_or_event_id")
        previous = next((r for r in s["journal"] if r["event_id"] == args.id), None)
        if previous:
            if previous["type"] not in ("green", "red") or previous["revision"] != args.rev + 1:
                raise ValueError("conflicting_event_id")
            kind = previous["type"]
        else:
            if s["revision"] != args.rev:
                raise ValueError("stale_revision")
            kind = s["step"]
        if kind in ("red", "green"):
            # Replay through the normal journal's request digest check. Do not
            # re-run checks or attribute pending changes to a duplicate event.
            git = {}

            def before_checks(now):
                git.update(_checked(s, now))

            event = actions.Event(args.flow, args.rev, args.id, kind)
            result = workflow.event_locked(s, event, before_checks=before_checks)
            if git:
                result["git"] = git
            return dict(result, operation=kind)
        if kind != "ci":
            return dict(workflow.view(s), git=_checked(s), operation="inspect")
    # ship rechecks the flow/revision under lock on every observation, and
    # releases the lock during each wait. No intermediate model callbacks.
    result = workflow.ship(args.flow, args.rev, args.polls, ci_only=True)
    return dict(result, operation="ci", observations=result["revision"] - args.rev)


def reconcile(*, shadow=False, all_flows=False, dry_run=False):
    from . import batch, recovery
    if shadow:
        raise ValueError("shadow_reconciliation_forbidden")
    if all_flows:
        return batch.reconcile_all(dry_run=dry_run)
    if not (DATA / "engine.lock").is_file():
        raise ValueError("missing_flow_lock")
    with store.lock():
        return recovery.sync(store.load(store.STATE), dry_run=dry_run)


def watchdog(*, minutes=60, local_only=False, shadow=False):
    from . import alerts, batch
    if shadow:
        raise ValueError("shadow_watchdog_forbidden")
    summary = alerts.scan(minutes)
    if not local_only:
        summary["github"] = batch.detect()
    return summary


def prune_logs(*, shadow=False):
    if shadow:
        raise ValueError("enforce_only")
    with store.lock():
        return check_logs.prune(store.load(store.STATE))


def task_context(*, shadow=False, **options):
    from . import context
    if shadow:
        raise ValueError("enforce_only")
    with store.lock():
        s = store.load(store.STATE)
        from . import budget
        budget.require(s)
        if "consumer" in options:
            return context.read(s, **options)
        return context.handoff(s, **options)


def compact(view):
    """Project engine views, keeping exact review fields and all gate evidence."""
    if not isinstance(view, dict) or not {"flow_id", "step", "revision"} <= view.keys():
        return view
    if "pointer" in view and "instructions" in view:
        fields = ("pointer", "step", "role", "instructions", "expected", "diagnostic", "context_budget", "warnings")
        return {k: view[k] for k in fields if k in view}
    if "expected" not in view and "journal" not in view:
        return view  # Other command contracts such as handoff or reconciliation.
    keep = ("instructions", "diagnostic", "flow_id", "step", "revision", "route", "mode", "reason", "expected", "owners",
            "evidence", "evidence_blockers", "matrix", "task_budget", "decision", "operation", "observations", "duplicate", "git", "last_checks", "reports",
            "report_fields", "ci_status", "pr_status", "delivery_status", "mr_id", "pushed_sha",
            "missing_checks", "candidate_since", "failure_kind", "failure_evidence", "merged_at",
            "auto_publish", "chat_replies", "chat_binding", "chat_prompts", "publication_plan", "analysis", "gates", "divergences")
    result = {k: view[k] for k in keep if k in view and (k == "expected" or view[k] not in ({}, []))}
    if "expected" in view and "local_checks" in view:
        result["local_checks"] = view["local_checks"]
    if view.get("optional_failures"):
        result["optional_failures"] = view["optional_failures"]
    if view["step"] in core.GATES:
        for k in ("snapshot", "diff_base", "spec_hash", "cycles"):
            if k in view:
                result[k] = view[k]
    if view.get("publication", {}).get("intent"):
        result["pending_write"] = view["publication"]["intent"]
    if view.get("previous_ci"):
        result["previous_ci"] = view["previous_ci"]
    if view.get("last_checks"):
        # A nonzero test exit in RED can be the expected result. Distinguish
        # that stage from a failed GREEN check without exposing log contents.
        failed = [k for k, check in view["last_checks"].items()
                  if check.get("required", True) and check["exit"] and check.get("reason") != "expected_failure"]
        if not view.get("duplicate"):
            if view.get("operation") == "red":
                result["expected_failure"] = True
            elif view.get("operation") == "green" and failed:
                result["failed_checks"] = failed
    return result


def error(reason, *, compact=True):
    # TimeoutExpired and CalledProcessError stringify the full argv.
    if isinstance(reason, subprocess.TimeoutExpired):
        message = "command_timeout"
    elif isinstance(reason, subprocess.SubprocessError):
        message = "command_failed"
    else:
        message = str(reason)
    code, _, detail = message.partition(":")
    from .gate_evidence import SECRET
    if SECRET.search(message):
        message = code + ":[redacted]" if re.fullmatch(r"[a-zA-Z_]+", code) else "[redacted]"
    result = dict(accepted=False, reason=message[:480] if compact else message)
    note = guidance.rejected(reason)
    if note:
        result["diagnostic"] = note
    if compact and len(message) > 480:
        result["truncated"] = True
    if code in guidance.CHECKS and re.fullmatch(
            r"\.agents/deliver/checks/[a-zA-Z0-9_-]+/[0-9]+/[0-9]+/[a-z][a-z0-9_-]*\.log", detail):
        result["log"] = detail
    return result
