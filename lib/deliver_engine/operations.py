"""Small, revision-bound workflows for the orchestrator. No role or gate decisions."""
from argparse import Namespace
import re
import subprocess

from . import core, store
from .workspace import changed, evidence, guard, inspect


def _validate(s, now):
    current = evidence(s, now["files"])
    if s["step"] == "publish":
        core.authorize_publication(s, current)
    else:
        guard(s, now, "read_only")
        if any(s.get(k) != v for k, v in current.items() if k != "base"):
            raise ValueError("stale_evidence")


def preflight(s):
    from . import budget, cli
    status = budget.require(s, persist=False)
    _validate(s, inspect(s))
    return cli.view(s, status=status)


def _git(s, now):
    # inspect() already compared main HEAD, index, tracked and untracked files
    # to the initial snapshot. Existing dirty main files remain untouched.
    return dict(main_unchanged=True, main_branch=s["main_before"]["branch"],
                branch=now["branch"], head=now["head"],
                changed_since_event=changed(s["before"]["files"], now["files"]))


def _checked(s):
    now = inspect(s)
    if s["step"] in ("implement", "tests", "red", "spike", "spec", "contract"):
        # Permit pending edits only inside the current writer's scope.
        baseline = s
        if s["step"] == "spec" and s["journal"][-1]["step"] == "gate_spike":
            baseline = dict(s, before=dict(s["before"], files=s["initial_files"]))
        guard(baseline, now, s["step"])
    else:
        _validate(s, now)
    return _git(s, now)


def git_check():
    with store.lock():
        s = store.load(store.STATE)
        return dict(flow_id=s["flow_id"], revision=s["revision"], step=s["step"], git=_checked(s))


def run(args):
    """Stop at a decision, review or writer. Never invoke a publisher."""
    from . import cli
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
            git = None if previous else _checked(s)
            event = Namespace(command="event", shadow=False, flow=args.flow, rev=args.rev,
                              type=kind, id=args.id, observed=None, mr_id=None)
            result = cli.update(event)
            if git is not None:
                result["git"] = git
            return dict(result, operation=kind)
        if kind != "ci":
            return dict(cli.view(s), git=_checked(s), operation="inspect")
    # ship rechecks the flow/revision under lock on every observation, and
    # releases the lock during each wait. No intermediate model callbacks.
    result = cli.ship(args)
    return dict(result, operation="ci", observations=result["revision"] - args.rev)


def compact(view):
    """Project engine views, keeping exact review fields and all gate evidence."""
    if not isinstance(view, dict) or not {"flow_id", "step", "revision"} <= view.keys():
        return view
    if "expected" not in view and "journal" not in view:
        return view  # Other command contracts such as handoff or reconciliation.
    keep = ("flow_id", "step", "revision", "route", "mode", "reason", "expected", "owners",
            "evidence", "evidence_blockers", "matrix", "task_budget", "decision", "operation", "observations", "duplicate", "git", "last_checks", "reports",
            "report_fields", "ci_status", "pr_status", "delivery_status", "mr_id", "pushed_sha",
            "missing_checks", "candidate_since", "failure_kind", "failure_evidence", "merged_at",
            "auto_publish", "chat_replies", "chat_binding", "chat_prompts", "publication_plan", "analysis", "gates", "divergences")
    result = {k: view[k] for k in keep if k in view and view[k] not in ({}, [])}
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


def error(reason):
    # TimeoutExpired and CalledProcessError stringify the full argv.
    if isinstance(reason, subprocess.TimeoutExpired):
        message = "command_timeout"
    elif isinstance(reason, subprocess.SubprocessError):
        message = "command_failed"
    else:
        message = str(reason)
    result = dict(accepted=False, reason=message[:480])
    if len(message) > 480:
        result["truncated"] = True
    if message.startswith(("expected_failure_missing:", "target_not_passed:",
                           "command_start_failed:", "command_timeout:")):
        result["log"] = message.split(":", 1)[1]
    return result
