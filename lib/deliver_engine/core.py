"""Pure workflow rules. The CLI authenticates decisions and collects evidence."""
from __future__ import annotations

from copy import deepcopy
from typing import TYPE_CHECKING

from . import local_checks
from .steps import Decision, Step

if TYPE_CHECKING:
    from typing import Literal, Mapping, Optional
    from .transitions import CheckEvidence, Event, Evidence, GateDecision, Review, State

FORGES = ("github", "gitlab")
CLASSES = {
    "light": ("patch",),
    "spec": ("minor", "major"),
    "prototype-first": ("minor", "major"),
    "contract-first": ("major",),
}
GATES = ("gate_a", "gate_b", "gate_spike", "gate_contract")
TERMINAL = ("done", "aborted")


def steps(route: str, order: str = "code-first") -> list[Step]:
    if route not in CLASSES:
        raise ValueError("invalid_route")
    if order not in ("code-first", "tests-first"):
        raise ValueError("invalid_order")
    seq: list[Step] = [Step.INTAKE, Step.WORKTREE]
    if route != "light":
        seq.append(Step.CLASSIFY)
        if route == "prototype-first":
            seq.extend([Step.SPIKE, Step.GATE_SPIKE])
        if route == "contract-first":
            seq.extend([Step.CONTRACT, Step.GATE_CONTRACT])
        seq.extend([Step.SPEC, Step.SPEC_REVIEW, Step.GATE_A])
    seq.extend([Step.RED, Step.IMPLEMENT] if order == "tests-first" else [Step.IMPLEMENT, Step.TESTS])
    return seq + [Step.GREEN, Step.REVIEW, Step.GATE_B, Step.PUBLISH]


def labels(route: str, order: str = "code-first") -> list[str]:
    titles: dict[str, str] = {gate: "your review" for gate in GATES}
    titles.update(spec="spec draft", spec_review="spec review", red="tests (red)",
                  green="green loop", review="code review", publish="mr")
    if route == "light":
        titles["intake"] = "intake+plan"
    return [titles.get(step, step) for step in steps(route, order)]


def initial(route: str, klass: str, order: str, flow_id: object) -> State:
    seq = steps(route, order)
    if klass not in CLASSES[route]:
        raise ValueError("invalid_class")
    if not isinstance(flow_id, str) or not flow_id:
        raise ValueError("invalid_flow")
    return {
        "route": route, "class": klass, "spec_order": order, "flow_id": flow_id,
        "step": seq[2 if route == "light" else 3],
        "cycles": dict.fromkeys(("spec_review", "green_loop", "code_review"), 0),
        "gates": {gate: "pending" if gate in seq else "skipped" for gate in GATES},
        "approvals": {},
    }


def reviewers(state: State) -> list[str]:
    if state["step"] == "spec_review":
        roles = ["deliver-spec-linter"]
        if state["class"] == "major":
            roles.append("deliver-spec-reviewer")
        return roles
    if state["step"] == "review":
        roles = ["deliver-correctness-reviewer"]
        if state["class"] == "major":
            roles.append("deliver-code-reviewer")
        return roles
    return []


def expected(state: State) -> list[str]:
    step = state["step"]
    if step in TERMINAL:
        return []
    if step == "blocked":
        return ["abort"]
    if step == "ci":
        return ["ci", "abort"] + (["fix_ci"] if state.get("ci_status") == "failed" else [])
    events = [d.value for d in Decision] if step in GATES else ["published" if step == "publish" else step]
    return events + ["invalidate", "abort"]


def _move(state: State, step: Step) -> None:
    state["step"] = step
    if step in GATES:
        state["gates"][step] = "waiting"


def _revoke(state: State, gate: str) -> None:
    state["gates"][gate] = "pending"
    state["approvals"].pop(gate, None)
    if gate == "gate_a":
        state.pop("red_evidence", None)


if TYPE_CHECKING:
    Binding = Literal["snapshot", "spec_hash", "diff_base", "contract_hash", "flow_id"]


def _require(state: State, gate: str, *fields: Binding) -> None:
    approval = state["approvals"].get(gate)
    if state["gates"][gate] != "approved" or approval is None or any(
        not approval.get(field) or approval[field] != state.get(field) for field in fields
    ):
        raise ValueError("approval_required")


def _block(state: State, reason: str) -> None:
    state["step"] = Step.BLOCKED
    state["reason"] = reason


def _is_list(value: object) -> bool:
    # The CLI also passes untyped data from persisted JSON and reviewer reports.
    return isinstance(value, list)


def _retry(state: State, owners: list[str]) -> None:
    legal = ("tester", "implementer", "orchestrator")
    if not _is_list(owners) or not owners or any(owner not in legal for owner in owners):
        raise ValueError("invalid_owners")
    state["owners"] = sorted(set(owners))
    _revoke(state, "gate_b")
    _move(state, Step.TESTS if state["owners"] == ["tester"] else Step.IMPLEMENT)


def _limit(state: State, counter: str, success: bool) -> bool:
    """Track total work for metrics and consecutive failures for the stop rule."""
    state["cycles"][counter] += 1
    failed = state.setdefault("failures", {})
    failed[counter] = 0 if success else failed.get(counter, 0) + 1
    return failed[counter] >= 3


def _review(state: State, event: Review) -> None:
    step = state["step"]
    roles = event.get("reviewers")
    if not _is_list(roles) or any(r not in roles for r in reviewers(state)):
        raise ValueError("reviewer_missing")
    verdict = event.get("verdict")
    if verdict not in ("OBJECTIONS", "NO_OBJECTIONS"):
        raise ValueError("invalid_verdict")
    counter = "spec_review" if step == "spec_review" else "code_review"
    if _limit(state, counter, verdict == "NO_OBJECTIONS"):
        _block(state, counter + "_limit")
    elif verdict == "NO_OBJECTIONS":
        _move(state, Step.GATE_A if step == "spec_review" else Step.GATE_B)
    elif step == "spec_review":
        _move(state, Step.SPEC)
    else:
        _retry(state, event.get("owners", ["orchestrator"]))


def _decide(state: State, event: GateDecision, seq: list[Step]) -> None:
    gate = state["step"]
    if (event.get("trusted") is not True or event.get("flow_id") != state["flow_id"]
            or event.get("gate") != gate):
        raise ValueError("untrusted_decision")
    if Decision(event["type"]) == Decision.REJECT:
        _revoke(state, gate)
        if gate == "gate_b":
            _retry(state, ["orchestrator"])
        else:
            _move(state, seq[seq.index(gate) - (2 if gate == Step.GATE_A else 1)])
        return
    state["gates"][gate] = "approved"
    state["approvals"][gate] = {
        "snapshot": state.get("snapshot"), "spec_hash": state.get("spec_hash"),
        "contract_hash": state.get("contract_hash"), "diff_base": state.get("diff_base"), "flow_id": state["flow_id"]
    }
    _move(state, seq[seq.index(gate) + 1])


def _invalidate(state: State, event: Evidence, seq: list[Step]) -> None:
    if state.get("publication"):
        raise ValueError("publication_requires_reconciliation")
    if state["route"] == "light" and state.get("spec_hash", event["spec_hash"]) != event["spec_hash"]:
        raise ValueError("new_intake_required")
    step = state["step"]
    if step == "tests" and step not in seq:
        step = Step.IMPLEMENT
    index = seq.index(step)
    _revoke(state, "gate_b")
    state.pop("owners", None)
    if "gate_contract" in seq and state.get("contract_hash") != event.get("contract_hash"):
        _revoke(state, "gate_contract")
        _revoke(state, "gate_a")
        _move(state, Step.CONTRACT)
    elif step in ("spike", "gate_spike", "contract", "gate_contract", "spec"):
        _move(state, Step(step.replace("gate_", "")))
    elif "gate_a" in seq and (index <= seq.index(Step.GATE_A) or state.get("spec_hash") != event["spec_hash"]):
        _revoke(state, "gate_a")
        _move(state, Step.SPEC)
    elif index >= seq.index(Step.GREEN):
        _move(state, Step.GREEN)
    elif "red" in seq:
        state.pop("red_evidence", None)
        _move(state, Step.RED)
    else:
        _move(state, Step.IMPLEMENT)


def _ci(state: State, sha: Optional[str], status: Optional[str], failure: Optional[str]) -> None:
    pushed = state.get("pushed_sha")
    if not pushed or sha != pushed:
        raise ValueError("stale_ci")
    state.pop("failure_kind", None)
    if status == "success":
        _move(state, Step.DONE)
    elif status == "failed":
        if failure:
            state["failure_kind"] = failure
        if failure in ("infrastructure", "flaky", "unknown"):
            state["ci_status"] = status
            return
        if state.get("follow_up"):
            _block(state, "pipeline_failed")
        else:
            state["follow_up"] = True
            state.pop("publication", None)
            _retry(state, ["implementer"])
    elif status not in ("pending", "running", "timeout", "manual", "canceled", "skipped", "error"):
        raise ValueError("invalid_ci_status")
    state["ci_status"] = status


def _proof(event: CheckEvidence, key: str) -> dict[str, object]:
    proof = event.get("checks", {}).get(key, {})
    if (proof.get("reason") != "expected_failure" or proof.get("exit") != 1 or
            not all(proof.get(k) for k in ("log", "sha256", "test_id", "test_hash"))):
        raise ValueError("red_required")
    return proof


def _match_green(red: Mapping[str, object], green: Mapping[str, object]) -> None:
    if (green.get("exit") != 0 or green.get("reason") != "passed" or
            any(not red.get(k) or red[k] != green.get(k) for k in ("test_id", "test_hash", "test_sha256", "test_path"))):
        raise ValueError("regression_mismatch")


def _require_red(state: State, invalidating: bool = False) -> None:
    if state["spec_order"] != "tests-first":
        return
    red = state.get("red_evidence", {})
    if not red.get("snapshot") or any(
        red.get(key) != state.get(key) for key in ("flow_id", "diff_base", "spec_hash")
    ):
        raise ValueError("red_required")
    if (not invalidating and state.get("mode") == "enforce"
            and state["step"] in ("review", "gate_b", "publish")):
        _match_green(red, state.get("last_checks", {}).get("test", {}))


def authorize_publication(state: State, evidence: Mapping[str, object]) -> None:
    """Preflight. Call before any external effects, not only when recording success."""
    if state["step"] != "publish":
        raise ValueError("unexpected_event")
    _require_red(state)
    local_checks.require_green(state, state.get("last_checks", {}))
    for key in ("snapshot", "spec_hash", "base"):
        if not evidence.get(key) or evidence[key] != state.get("diff_base" if key == "base" else key):
            raise ValueError("stale_" + key)
    if state["route"] == "contract-first":
        if evidence.get("contract_hash") != state.get("contract_hash"):
            raise ValueError("stale_contract")
        _require(state, "gate_contract", "contract_hash", "flow_id")
    if state["route"] == "prototype-first":
        _require(state, "gate_spike", "flow_id")
    if state["route"] != "light":
        _require(state, "gate_a", "spec_hash", "flow_id")
    _require(state, "gate_b", "snapshot", "spec_hash", "diff_base", "flow_id")


def apply(state: State, event: Event) -> State:
    """Apply one authenticated event. Storage owns revision and duplicate handling."""
    kind = event.get("type")
    if kind not in expected(state):
        raise ValueError("unexpected_event")
    s = deepcopy(state)
    step = s["step"]
    if event["type"] == "abort":
        _move(s, Step.ABORTED)
        return s

    seq = steps(s["route"], s["spec_order"])
    for field in ("snapshot", "spec_hash", "base"):
        if not isinstance(event.get(field), str) or not event[field]:
            raise ValueError("missing_" + field)
    base = s.get("diff_base")
    if base and base != event["base"]:
        raise ValueError("stale_base")
    s["diff_base"] = event["base"]
    if step in ("implement", "tests", "green", "review", "gate_b", "publish"):
        _require_red(s, invalidating=kind == "invalidate")
        if step in ("review", "gate_b") and kind != "invalidate":
            local_checks.require_green(s, s.get("last_checks", {}))
        if "gate_a" in seq:
            _require(s, "gate_a", "spec_hash", "flow_id")
    if "gate_spike" in seq and step not in ("spike", "gate_spike", "ci"):
        _require(s, "gate_spike", "flow_id")
    if kind == "invalidate":
        _invalidate(s, event, seq)
    else:
        if step in (*GATES, "spec_review", "review", "publish") and s.get("snapshot") != event["snapshot"]:
            raise ValueError("stale_snapshot")
        if step not in ("spike", "contract", "spec", "ci") and s.get("spec_hash", event["spec_hash"]) != event["spec_hash"]:
            raise ValueError("stale_spec")
        if "gate_contract" in seq and step not in ("contract", "ci"):
            contract = event.get("contract_hash")
            if not contract or contract != s.get("contract_hash"):
                raise ValueError("stale_contract")
            if step != "gate_contract":
                _require(s, "gate_contract", "contract_hash")
        if step == "red" and "gate_a" in seq:
            _require(s, "gate_a", "spec_hash")
        if event["type"] == "approve" or event["type"] == "reject":
            _decide(s, event, seq)
        elif event["type"] == "review" or event["type"] == "spec_review":
            _review(s, event)
        elif event["type"] == "green":
            if type(event.get("passed")) is not bool:
                raise ValueError("missing_check_result")
            if s["spec_order"] == "tests-first" and s.get("mode") == "enforce":
                if "red_evidence" not in s:
                    raise ValueError("red_required")
                red = s["red_evidence"]
                if "recheck" in event.get("checks", {}):
                    red.update(_proof(event, "recheck"))
                if event["passed"]:
                    _match_green(red, event.get("checks", {}).get("test", {}))
            if event["passed"]:
                local_checks.require_green(s, event.get("checks", {}))
            if _limit(s, "green_loop", event["passed"]):
                _block(s, "green_loop_limit")
            elif event["passed"]:
                _move(s, Step.REVIEW)
            else:
                _retry(s, [event.get("owner", "implementer")])
        elif event["type"] == "published":
            authorize_publication(s, event)
            if not event.get("pushed_sha") or not event.get("mr_id"):
                raise ValueError("missing_publication")
            s.update(pushed_sha=event["pushed_sha"], mr_id=str(event["mr_id"]))
            for key in ("previous_ci", "ci_status", "failure_kind"):
                s.pop(key, None)
            _move(s, Step.CI)
        elif event["type"] == "ci":
            _ci(s, event.get("sha"), event.get("status"), event.get("failure_kind"))
        elif kind == "fix_ci":
            _ci(s, s.get("pushed_sha"), "failed", "code")
        elif step in ("implement", "tests") and "owners" in s:
            owners = s.pop("owners")
            if step == "implement" and "tester" in owners:
                s["owners"] = ["tester"]
                _move(s, Step.TESTS)
            else:
                _move(s, Step.GREEN)
        else:
            if event["type"] == "red":
                if event.get("expected_failure") is not True:
                    raise ValueError("red_required")
                s["red_evidence"] = dict(snapshot=event["snapshot"], flow_id=s["flow_id"],
                                         diff_base=event["base"], spec_hash=event["spec_hash"])
                if s.get("mode") == "enforce":
                    s["red_evidence"].update(_proof(event, "test"))
            _move(s, seq[seq.index(step) + 1])
    if step != "ci":
        s.update(snapshot=event["snapshot"], spec_hash=event["spec_hash"])
        if "contract_hash" in event:
            s["contract_hash"] = event["contract_hash"]
    return s
