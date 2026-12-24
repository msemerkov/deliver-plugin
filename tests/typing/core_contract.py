"""Pyright must reject every marked line. Unused suppressions fail CI."""
from deliver_engine import core
from deliver_engine.transitions import Approval, GateDecision, Green, State


def accepted(state: State, gate: GateDecision, green: Green) -> None:
    core.apply(state, {"type": "abort"})
    core.apply(state, gate)
    core.apply(state, green)
    core.apply(state, {"type": "red", "snapshot": "s", "spec_hash": "p", "base": "b", "expected_failure": True})


def rejected(state: State) -> None:
    core.apply(state, {"type": "unknown"})  # pyright: ignore[reportArgumentType]
    core.apply(state, {"type": "approve", "snapshot": "s", "spec_hash": "p", "base": "b"})  # pyright: ignore[reportArgumentType]
    core.apply(state, {"type": "green", "snapshot": "s", "spec_hash": "p", "base": "b", "passed": "yes"})  # pyright: ignore[reportArgumentType]
    state["step"] = "unknown"  # pyright: ignore[reportGeneralTypeIssues]
    approval = Approval(snapshot="s", spec_hash="p", contract_hash=None, diff_base="b", flow_id=1)  # pyright: ignore[reportArgumentType]
    state["approvals"]["gate_b"] = approval
