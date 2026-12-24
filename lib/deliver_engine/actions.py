"""Collect verified evidence and execute effects for enforced transitions."""
from typing import NamedTuple, Optional

from . import check_logs, core, outcome, store
from .workspace import checkout, config_check, evidence, guard, guard_invalidation, inspect, safe


class Event(NamedTuple):
    """Fields correspond to the persisted v2 request digest, including defaults."""
    flow: str
    rev: int
    id: str
    type: str
    observed: Optional[str] = None
    mr_id: Optional[str] = None
    shadow: bool = False
    command: str = "event"


def require_terminal(s, kind):
    raise ValueError("operator_terminal_required")


def chat_authorized(s):
    from . import decisions, publish
    if (s["mode"] != "enforce" or s["step"] != "publish"
            or not s["config"].get("auto_publish") or s["config"].get("terminal_only")):
        return False
    row = s["journal"][-1]
    return (row["source"] == "chat_hook" and row["step"] == "gate_b"
            and row["type"] == "approve" and row["next_step"] == "publish"
            and row["evidence"].get("publication_plan") == publish.plan(s)
            and decisions.verify_publication(s))


def _decision(s, kind, now, e, chat, confirm):
    from . import decisions
    if any(s[k] != e[k] for k in ("snapshot", "spec_hash", "contract_hash")):
        raise ValueError("stale_evidence")
    if kind == "approve" and s["step"] == "gate_b":
        from . import gate_evidence
        gate_evidence.require(s, now)
    if chat is None:
        confirm(s, kind)
    elif not decisions.matches(s, *chat):
        raise ValueError("stale_chat_decision")
    else:
        e.update(receipt=decisions.witness(s, kind, chat[1], chat[2]), decision_session=chat[1])
        if kind == "approve" and s["step"] == "gate_b" and s["config"].get("auto_publish"):
            from . import publish
            e["publication_plan"] = publish.plan(s)
    e.update(gate=s["step"], trusted=True, flow_id=s["flow_id"])


def _publish(s, args, now, e, confirm):
    from . import budget, publish
    # Check the transition before calling any external writer.
    core.authorize_publication(s, e)
    if args.mr_id:
        e.update(publish.verify(s, now["head"], args.mr_id))
    else:
        if not s["config"].get("message"):
            raise ValueError("publication_message_required")
        if chat_authorized(s):
            e["authorization"] = "chat_gate_b"
        elif args.command == "ship":
            raise ValueError("chat_publication_not_authorized")
        else:
            confirm(s, "published")

        def snapshot():
            if e.get("authorization") and not chat_authorized(s):
                raise ValueError("publication_plan_changed")
            current = evidence(s, inspect(s)["files"])
            if current != {k: e[k] for k in current}:
                raise ValueError("changed_during_publication")
            return current["snapshot"]
        budget.require(s)
        e.update(publish.reconcile(s, lambda: store.persist(s), snapshot))
    return inspect(s)


def execute(s, args: Event, *, chat=None, confirm=require_terminal, before_checks=None):
    kind = args.type
    if kind not in core.expected(s):
        raise ValueError("unexpected_event")
    if kind == "abort" and s.get("publication", {}).get("intent"):
        raise ValueError("publication_requires_reconciliation")
    if kind == "abort":
        return core.apply(s, {"type": kind}), {}
    # CI observation is read-only and can follow a merge in the main checkout.
    now = checkout(".") if kind == "ci" else inspect(s)
    # run presents the same snapshot used for admission, after budget writes.
    # Always inspect again after commands, including between local checks.
    if before_checks is not None and kind in ("red", "green"):
        before_checks(now)
    e = dict(evidence(s, now["files"]), type=kind)
    if s["step"] == "spec" and next(store.transitions(s))["step"] == "gate_spike":
        guard(dict(s, before=dict(s["before"], files=s["initial_files"])), now, "spec")
    elif kind == "invalidate" and s["step"] in ("red", "tests", "implement", "spike", "contract", "spec"):
        guard(s, now, s["step"])
    elif kind == "invalidate":
        guard_invalidation(s, now)
    elif kind != "published":
        guard(s, now, kind)
    if kind == "contract" and not all(safe(p).is_file() for p in s["config"]["contracts"]):
        raise ValueError("missing_contract")
    if kind == "spec" and not all(safe(p).is_file() for p in s["config"]["specs"]):
        raise ValueError("missing_spec")
    if kind in ("approve", "reject"):
        _decision(s, kind, now, e, chat, confirm)
    if kind in ("review", "spec_review"):
        from . import checks
        e.update(checks.review(s))
    if kind in ("published", "ci"):
        from . import publish
    if kind == "published":
        now = _publish(s, args, now, e, confirm)
    if kind == "ci":
        e.update(sha=s["pushed_sha"], **publish.observe(s))
    with check_logs.capture(s, kind) as folder:
        if folder is not None:
            from . import checks
            e.update(checks.commands(s, red=kind == "red", files=now["files"], folder=folder))
        if kind in ("green", "red", "review", "spec_review", "approve", "reject", "published", "ci"):
            after = checkout(".") if kind == "ci" else inspect(s)
            if after != now or any(e[k] != v for k, v in evidence(s, after["files"]).items()):
                raise ValueError("changed_during_action")
        if kind == "fix_ci":
            e["intervention"] = True
        if kind == "approve" and s["step"] == "gate_b":
            from . import gate_evidence
            gate_evidence.require(s, after)
        result = core.apply(s, e)
    if kind == "published" and publish.supports(result, "merge_status"):
        # verify() has just required a single open same-repository request.
        outcome.update(result, {"pr_status": "open"})
    if kind == "ci":
        outcome.update(result, e)
    if result["step"] == "gate_b" and kind == "review" and result["config"].get("auto_labels"):
        from . import diagnostics
        analysis = diagnostics.analyze(result)
        labels = sorted(set(result["explicit_labels"] + analysis["recommended_labels"]))
        result["config"]["labels"] = labels
        config_check(result["config"])
    if kind == "review" and result["step"] == "gate_b":
        from . import gate_evidence
        gate_evidence.seal(result, e)
    if kind == "ci" and e["status"] == "failed" and s.get("legacy_step"):
        result.update(step="blocked", reason="legacy_failure_requires_reassessment")
    result["before"] = now
    return result, e
