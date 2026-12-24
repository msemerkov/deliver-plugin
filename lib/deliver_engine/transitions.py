"""Typed workflow data. JSON stays in the v2 wire format, including on Python 3.9."""
from typing import Literal, Optional, TypedDict, Union

from .steps import Decision as Decision, Step as Step


class Approval(TypedDict):
    snapshot: Optional[str]
    spec_hash: Optional[str]
    contract_hash: Optional[str]
    diff_base: Optional[str]
    flow_id: str


Checks = dict[str, dict[str, object]]
RequiredState = TypedDict("RequiredState", {
    "route": str, "class": str, "spec_order": str, "flow_id": str, "step": Step,
    "cycles": dict[str, int], "gates": dict[str, str], "approvals": dict[str, Approval],
})


class State(RequiredState, total=False):
    """Fields owned or consumed by the transition rules, excluding CLI metadata."""
    config: dict[str, object]
    local_checks: list[dict[str, object]]
    mode: str
    reason: str
    failures: dict[str, int]
    owners: list[str]
    snapshot: str
    spec_hash: str
    contract_hash: str
    diff_base: str
    last_checks: Checks
    red_evidence: dict[str, object]
    publication: dict[str, object]
    mr_id: str
    pushed_sha: str
    previous_ci: object
    ci_status: str
    failure_kind: str
    follow_up: bool


class Abort(TypedDict):
    type: Literal["abort"]


class OptionalEvidence(TypedDict, total=False):
    contract_hash: str


class Evidence(OptionalEvidence):
    snapshot: str
    spec_hash: str
    base: str


class Action(Evidence):
    type: Literal["spike", "contract", "spec", "implement", "tests", "invalidate", "fix_ci"]


class GateDecision(Evidence):
    type: Literal["approve", "reject"]
    gate: Literal["gate_spike", "gate_contract", "gate_a", "gate_b"]
    trusted: bool
    flow_id: str


class ReviewFields(TypedDict, total=False):
    owners: list[str]


class Review(Evidence, ReviewFields):
    type: Literal["review", "spec_review"]
    reviewers: list[str]
    verdict: Literal["NO_OBJECTIONS", "OBJECTIONS"]


class CheckEvidence(Evidence, total=False):
    checks: Checks


class Red(CheckEvidence):
    type: Literal["red"]
    expected_failure: bool


class GreenFields(TypedDict, total=False):
    owner: str


class Green(CheckEvidence, GreenFields):
    type: Literal["green"]
    passed: bool


class Published(Evidence):
    type: Literal["published"]
    pushed_sha: str
    mr_id: Union[int, str]


class CiFields(TypedDict, total=False):
    failure_kind: str


class Ci(Evidence, CiFields):
    type: Literal["ci"]
    sha: str
    status: str


Event = Union[Abort, Action, GateDecision, Review, Red, Green, Published, Ci]
