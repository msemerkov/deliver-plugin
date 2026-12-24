"""Workflow entry points own the state lock and preserve journal ordering."""
from __future__ import annotations

import json
import re
import time
from typing import TYPE_CHECKING

from . import actions, alerts, core, outcome, store
from .views import view
from .workspace import digest, evidence, inspect, tree


if TYPE_CHECKING:
    from . import intake


def initialize(args: intake.Start | intake.Migration):
    from . import intake
    with store.lock():
        path = store.SHADOW if args.shadow else store.STATE
        old = None
        if path.is_symlink():
            raise ValueError("unsafe_state_file")
        if args.command == "migrate" and not args.shadow:
            old = store.load(path, allow_legacy=True)
            if old.get("version") == 2 and "legacy_step" in old:
                return view(old)
            if old.get("version") != 1:
                raise ValueError("expected_v1")
        elif path.exists() or args.command == "migrate":
            raise ValueError("state_exists_or_wrong_mode")
        return _save(intake.create(args, old))


def resume(*, shadow=False):
    from . import budget, decisions, publish
    with store.lock():
        s = store.load(store.SHADOW if shadow else store.STATE)
        session = decisions.session(s["host"])
        changed = session and session != s["session_id"] and s["step"] not in core.TERMINAL
        pending_main = False
        if not s.get("pushed_sha") or s["step"] == "publish":
            try:
                inspect(s)
            except ValueError as exc:
                if (str(exc) != "main_confirmation_required" or not changed
                        or not budget.METERS.intersection(s["config"].get("task_budget", {}))):
                    raise
                # review-main needs usage from this session before it can prompt.
                pending_main = True
        if changed:
            s.update(session_id=session, session_changed=True)
            budget.bind(s)
        if pending_main:
            return _save(s)
        status = budget.report(s)
        if not shadow and s["step"] not in core.TERMINAL and not (status and status["paused"]):
            if s["step"] == "publish" and s.get("publication") and actions.chat_authorized(s):
                return event_locked(s, publication_event(s, "recover"))
            elif publish.supports(s, "reconcile") and s.get("pushed_sha") and not s.get("legacy_step"):
                if s["step"] == "ci":
                    return event_locked(s, ci_event(s, "resume"))
                else:
                    from . import recovery
                    recovery.refresh(s)
        return _save(s)


def event(args: actions.Event, *, confirm=actions.require_terminal):
    with store.lock():
        s = store.load(store.SHADOW if args.shadow else store.STATE)
        return event_locked(s, args, confirm=confirm)


def event_locked(s, args: actions.Event, *, confirm=actions.require_terminal, chat=None, before_checks=None):
    """Caller holds store.lock() from loading this state through persistence."""
    if args.shadow != (s["mode"] == "shadow"):
        raise ValueError("wrong_event_mode")
    if args.flow != s["flow_id"] or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", args.id):
        raise ValueError("invalid_flow_or_event_id")
    request = digest(args._asdict())
    for row in s["journal"]:
        if row["event_id"] == args.id:
            if request != row["request"]:
                raise ValueError("conflicting_event_id")
            store.project(s)
            return dict(view(s), duplicate=True)
    if args.rev != s["revision"]:
        raise ValueError("stale_revision")
    if args.type != "abort" and "task_budget" in s["config"]:
        from . import budget
        budget.require(s)
    prior = s["step"]
    if args.shadow:
        e = json.loads(args.observed or "{}")
        if not isinstance(e, dict):
            raise ValueError("invalid_observation")
        event = dict(evidence(s, tree()), **e)
        event.update(type=args.type, trusted=True, flow_id=s["flow_id"], gate=prior)
        s = core.apply(s, event)
        observed = e.get("next_step")
        if observed and observed != s["step"]:
            s.setdefault("divergences", []).append(dict(
                revision=s["revision"] + 1, observed=observed, expected=s["step"]))
        source = "shadow"
    else:
        if args.observed is not None:
            raise ValueError("observation_in_enforce")
        s, e = actions.execute(s, args, chat=chat, confirm=confirm, before_checks=before_checks)
        source = "operator" if args.type in ("approve", "reject", "published") else "engine"
        if e.get("authorization") == "chat_gate_b":
            source = "engine"
        if chat is not None:
            source = "chat_hook"
    if "checks" in e:
        s["last_checks"] = e["checks"]
    reason = s.get("reason", e.get("status", "ok"))
    if e.get("passed") is False and s["step"] != "blocked":
        reason = "check_failed"
    elif e.get("verdict") == "OBJECTIONS" and s["step"] != "blocked":
        reason = "objections"
    store.append(s, args.id, request, args.type, prior, source, reason)
    s["journal"][-1]["evidence"] = e
    return _save(s)


def _save(s):
    outcome.update(s)
    status = None
    if "task_budget" in s["config"]:
        from . import budget
        status = budget.report(s, capture=True)
    store.persist(s)
    store.project(s)
    alerts.notify(s)
    return view(s, status=status)


def publication_event(s, command):
    rev = s["revision"]
    return actions.Event(s["flow_id"], rev, f"{command}-published-{rev}", "published", command="ship")


def ci_event(s, command):
    rev = s["revision"]
    return actions.Event(s["flow_id"], rev, f"{command}-ci-{rev}", "ci")


def ship(flow, rev, polls=120, *, shadow=False, ci_only=False):
    """Publish once and poll in bounded batches. Release the lock between observations."""
    from . import publish
    if shadow or not 1 <= polls <= 240:
        raise ValueError("invalid_ship_options")
    remaining = polls
    cancellations = 0
    while True:
        with store.lock():
            s = store.load(store.STATE)
            if flow != s["flow_id"] or rev != s["revision"]:
                raise ValueError("stale_ship_request")
            if s["step"] not in ("publish", "ci"):
                raise ValueError("unexpected_ship_step")
            if ci_only and s["step"] != "ci":
                raise ValueError("unexpected_run_step")
            kind = "published" if s["step"] == "publish" else "ci"
            event = publication_event(s, "ship") if kind == "published" else ci_event(s, "ship")
            result = event_locked(s, event)
        rev = result["revision"]
        if result.get("task_budget", {}).get("paused"):
            return result
        if kind == "published":
            continue
        remaining -= 1
        status = result.get("ci_status")
        cancellations = cancellations + 1 if status == "canceled" else 0
        # A labeled event can cancel the first run before its replacement is visible.
        grace = publish.supports(s, "cancellation_grace") and 0 < cancellations < 3
        if not remaining or (not grace and status not in ("pending", "running")):
            if status in ("pending", "running") and polls >= 120:
                alerts.notify_stall(s, result["revision"])
            return result
        time.sleep(15)


def extend_budget(flow, rev, limits, *, shadow=False, confirm=actions.require_terminal):
    with store.lock():
        s = store.load(store.SHADOW if shadow else store.STATE)
        if flow != s["flow_id"] or rev != s["revision"]:
            raise ValueError("stale_budget_request")
        if "task_budget" not in s["config"] or s["step"] in (*core.TERMINAL, "blocked"):
            raise ValueError("no_active_budget")
        from . import budget
        budget.extend(s, json.loads(limits), confirm)
        status = budget.report(s, capture=True)
        store.persist(s)
        return view(s, status=status)


def sync_chat(*, shadow=False):
    from . import decisions
    if shadow:
        raise ValueError("shadow_chat_forbidden")
    with store.lock():
        return decisions.sync(store.load(store.STATE))


def status(*, shadow=False):
    s = store.load(store.SHADOW if shadow else store.STATE)
    if "task_budget" in s["config"]:
        from . import budget
        s["task_budget"] = budget.report(s)
    return s
