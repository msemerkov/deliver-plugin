"""Runtime wire values, shared with the static transition contracts."""
from enum import Enum


class Step(str, Enum):
    INTAKE = "intake"
    WORKTREE = "worktree"
    CLASSIFY = "classify"
    SPIKE = "spike"
    GATE_SPIKE = "gate_spike"
    CONTRACT = "contract"
    GATE_CONTRACT = "gate_contract"
    SPEC = "spec"
    SPEC_REVIEW = "spec_review"
    GATE_A = "gate_a"
    RED = "red"
    IMPLEMENT = "implement"
    TESTS = "tests"
    GREEN = "green"
    REVIEW = "review"
    GATE_B = "gate_b"
    PUBLISH = "publish"
    CI = "ci"
    BLOCKED = "blocked"
    DONE = "done"
    ABORTED = "aborted"

    def __str__(self) -> str:
        return self.value


class Decision(str, Enum):
    APPROVE = "approve"
    REJECT = "reject"
