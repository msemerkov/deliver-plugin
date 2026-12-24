"""Reconcile a previous publication without replacing in-progress corrective work."""
from copy import deepcopy
import time

from . import budget, core, gate_evidence, guidance, outcome, publish, store
from .workspace import checkout, digest, evidence


def refresh(s, observed=None):
    previous = s["step"]
    sha = s["pushed_sha"]
    journal = s["journal"]
    # Baseline decisions change only the operator checkout. Keep the adjacent
    # workflow transitions for checking CI history and the actual Gate B proof.
    history = store.transitions(s)
    only_ci = True
    for row in history:
        if row["type"] == "published":
            break
        if row["type"] not in ("ci", "sync_ci", "fix_ci"):
            only_ci = False
    else:
        raise ValueError("unverified_publication_history")
    if (row["evidence"].get("pushed_sha") != sha
            or str(row["evidence"].get("mr_id")) != str(s["mr_id"])):
        raise ValueError("unverified_publication_history")
    if observed is None:
        observed = dict(publish.observe(s), sha=sha)
        outcome.update(s, observed)
    # No extra journal event while a new decision or a new publication is pending.
    # A revision change would silently invalidate the displayed choice.
    if previous in core.GATES or previous == "publish":
        s["previous_ci"] = observed
        return
    now = checkout(".")
    proof = evidence(s, now["files"])
    untouched = (now == s["before"] and now["head"] == sha
                 and all(row["evidence"].get(k) == v for k, v in proof.items())
                 and only_ci)
    if previous in ("ci", "done") and not untouched:
        raise ValueError("published_worktree_changed")
    if previous in ("ci", "done"):
        s.update(step="done" if observed["status"] == "success" else "ci",
                 ci_status=observed["status"])
        if observed.get("failure_kind"):
            s["failure_kind"] = observed["failure_kind"]
        else:
            s.pop("failure_kind", None)
    elif untouched and observed["status"] in ("success", "running", "pending"):
        approval = next(history, {})
        decision = approval.get("evidence", {})
        if (approval.get("step") != "gate_b" or approval["type"] != "approve"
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


def sync(s, dry_run=False, probe_only=False):
    """Observe GitHub under the caller's lock. Never resume writes or rebind a chat."""
    if (s["mode"] != "enforce" or not publish.supports(s, "reconcile") or s.get("legacy_step")
            or s["step"] in ("aborted", "publish") or s.get("publication", {}).get("intent")
            or not s.get("pushed_sha") or not s.get("mr_id")):
        raise ValueError("no_reconcilable_github_publication")
    binding = s.get("publication", {}).get("binding")
    if binding and binding[-1] != publish.origin_hash():
        raise ValueError("publication_origin_changed")
    budget.require(s, persist=not (dry_run or probe_only))
    original = deepcopy(s)
    observed = publish.observe(s)
    if observed.get("candidate") and not probe_only:
        # Keep the first sample in memory, including for a dry run. The same
        # quiet period applies as in ship, even for an already merged PR.
        time.sleep(15)
        budget.require(s, persist=False)
        sample = dict(s, journal=[*s["journal"], {"evidence": observed}])
        observed = publish.observe(sample)
        if observed.get("candidate"):
            raise ValueError("ci_still_settling")
    if not observed.get("pr_status"):
        raise ValueError("missing_pr_status")
    if store.load(store.STATE) != original:
        raise ValueError("flow_changed_during_reconciliation")
    state = deepcopy(s)
    observation = dict(observed, sha=s["pushed_sha"])
    outcome.update(state, observation)
    if not (probe_only and observed.get("candidate")):
        refresh(state, observation)
    outcome.update(state)
    changed = state != original
    discrepancy = (state.get("pr_status") != original.get("pr_status")
                   or state.get("ci_status") != original.get("ci_status")
                   or state["step"] != original["step"]
                   or (observed["status"] != original.get("ci_status") and not observed.get("candidate"))
                   or (probe_only and observed.get("candidate") and s.get("ci_status") != "success")
                   or (state["pr_status"] == "merged" and state["delivery_status"] != "completed"))
    if not dry_run and not probe_only:
        if changed:
            store.persist(state)
        store.project(state)
    result = {k: state.get(k) for k in ("flow_id", "branch", "mr_id", "revision", "step", "pushed_sha",
                                         "ci_status", "pr_status", "merged_at", "delivery_status")}
    result.update(changed=changed, discrepancy=bool(discrepancy), dry_run=dry_run or probe_only,
                  remote_ci="confirming" if observed.get("candidate") else observed["status"],
                  run_ids=observed.get("run_ids", []),
                  superseded_run_ids=observed.get("superseded_run_ids", []))
    if state["step"] == "ci" and observed.get("missing_checks"):
        result.update(missing_checks=gate_evidence.clean(observed["missing_checks"]), diagnostic=guidance.missing_ci())
    return result
