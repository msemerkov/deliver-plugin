"""Operator-only baseline changes. Never stage, restore or edit either tree."""
import uuid

from . import budget, operations, store, workspace


def _capture(s):
    agent = workspace.checkout(".")
    if s["step"] == "publish" and agent["index"] != s["before"]["index"]:
        # A main edit can interrupt publication between git add and commit.
        # Only tolerate a fully staged, still approved snapshot at the same HEAD.
        if (agent["head"] != s["before"]["head"]
                or workspace.git("diff", "--no-ext-diff", "--name-only", "-z")
                or any(name and not workspace.under(name, workspace.EXCLUDE)
                       for name in workspace.git("ls-files", "--others", "--exclude-standard", "-z").split("\0"))
                or workspace.git("diff", "--cached", "--name-only", "-z", "--", *workspace.EXCLUDE)):
            raise ValueError("HEAD_or_index_changed")
        operations._checked(s, agent)
    elif s["step"] in ("spec_review", "gate_a", "gate_b", "gate_contract", "gate_spike",
                       "green", "review", "publish") and not s.get("publication"):
        # Keep late edits pending. Only invalidate can bind them and restart
        # checks. Approval here never updates the agent snapshot or its proofs.
        workspace.guard_invalidation(s, agent)
    else:
        if s["step"] == "publish":
            workspace.guard(s, agent, "read_only")
        operations._checked(s, agent)
    binding = workspace.evidence(s, agent["files"])
    main = workspace.checkout(s["main"])
    return main, workspace.digest([agent, binding])


def _preview(s, main, agent):
    before = s["main_before"]
    old, new = before["files"], main["files"]
    files = dict(added=sorted(new.keys() - old.keys()), deleted=sorted(old.keys() - new.keys()),
                 modified=sorted(p for p in old.keys() & new.keys() if old[p] != new[p]))
    result = dict(flow_id=s["flow_id"], revision=s["revision"], main=s["main"],
                  before=workspace.digest(before), after=workspace.digest(main), agent=agent, files=files)
    for key in ("head", "index", "branch"):
        if before[key] != main[key]:
            result[key] = dict(before=before[key], after=main[key])
    return result


def review(*, flow, rev, confirm, shadow=False):
    if shadow:
        raise ValueError("enforce_only")
    with store.lock():
        s = store.load(store.STATE)
        if flow != s["flow_id"]:
            raise ValueError("invalid_flow_or_event_id")
        if rev != s["revision"]:
            raise ValueError("stale_revision")
        if s["config"].get("main_checkout") != "interactive":
            raise ValueError("main_checkout_strict")
        if not workspace.can_review_main(s):
            raise ValueError("main_review_unavailable")
        budget.require(s)
        main, agent = _capture(s)
        if main == s["main_before"]:
            raise ValueError("main_checkout_unchanged")
        preview = _preview(s, main, agent)

    # No lock while the operator checks the files. Even an in-scope writer edit
    # or a concurrent decision on the same step invalidates this prompt.
    decision = confirm(preview)
    if decision not in ("approve", "reject"):
        raise ValueError("main_confirmation_required")
    with store.lock():
        if store.load(store.STATE) != s or _capture(s) != (main, agent):
            raise ValueError("main_preview_changed")
        budget.require(s)
        if decision == "approve":
            s["main_before"] = main
        store.append(s, uuid.uuid4().hex, workspace.digest([preview, decision]),
                     "main_baseline", s["step"], "operator")
        s["journal"][-1]["evidence"] = dict(decision=decision, intervention=True,
                                             before=preview["before"], after=preview["after"], agent=agent)
        store.persist(s)
        store.project(s)
        return dict(flow_id=flow, revision=s["revision"], step=s["step"],
                    decision=decision, paused=decision == "reject")
