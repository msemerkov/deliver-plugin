"""Reconcile a previous publication without replacing in-progress corrective work."""
from . import core, publish, store
from .workspace import checkout, digest, evidence


def refresh(s):
    previous = s["step"]
    sha = s["pushed_sha"]
    journal = s["journal"]
    row = next((r for r in reversed(journal) if r["type"] == "published"), None)
    if not row or row["evidence"].get("pushed_sha") != sha:
        raise ValueError("unverified_publication_history")
    observed = dict(publish.observe(s), sha=sha)
    # No extra journal event while a new decision or a new publication is pending.
    # A revision change would silently invalidate the displayed choice.
    if previous in core.GATES or previous == "publish":
        s["previous_ci"] = observed
        return
    now = checkout(".")
    proof = evidence(s, now["files"])
    untouched = (now == s["before"] and now["head"] == sha
                 and all(row["evidence"].get(k) == v for k, v in proof.items())
                 and all(r["type"] in ("ci", "sync_ci", "fix_ci") for r in journal[row["revision"]+1:]))
    if untouched and observed["status"] in ("success", "running", "pending"):
        approval = journal[row["revision"]-1]
        decision = approval.get("evidence", {})
        if (approval["step"] != "gate_b" or approval["type"] != "approve"
                or decision.get("flow_id") != s["flow_id"]
                or not all(decision.get(k) == v for k, v in proof.items())):
            raise ValueError("publication_approval_history_mismatch")
        # No new work, so we can return to watching exactly the previously
        # approved publication. Never grant a new publication here.
        s["gates"]["gate_b"] = "approved"
        s["approvals"]["gate_b"] = {k: s.get(k) for k in (
            "snapshot", "spec_hash", "contract_hash", "diff_base", "flow_id")}
        s.update(step="done" if observed["status"] == "success" else "ci",
                 ci_status=observed["status"])
        for key in ("owners", "reason", "failure_kind", "previous_ci"):
            s.pop(key, None)
    else:
        s["previous_ci"] = observed
    if journal[-1]["type"] == "sync_ci" and journal[-1]["evidence"] == observed and previous == s["step"]:
        return
    store.append(s, "sync-ci-" + str(s["revision"]), digest(observed), "sync_ci",
                 previous, "engine", observed["status"])
    journal[-1]["evidence"] = observed
