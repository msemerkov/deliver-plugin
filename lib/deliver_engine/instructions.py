"""Read-only step instructions. Transition and approval rules stay in the engine."""
from . import core
from .workspace import ROOT

WRITERS = {"implement": "deliver-implementer", "tests": "deliver-tester", "red": "deliver-tester"}
INTAKE = ("intake.md", "Intake")
GATE = ("gates.md", "Operator decisions")
REVIEW = ("review.md", "Independent review")
RECOVERY = ("recovery.md", "Stop")
# Goals and evidence describe work products, never commands or consent tokens.
STEPS = {
    "intake": ("Confirm the task and scope.", INTAKE, ["confirmed_task"]),
    "worktree": ("Verify the linked worktree.", ("setup.md", "Worktree"), ["worktree", "base"]),
    "classify": ("Confirm the class and route.", ("intake.md", "Class and route"), ["class", "route"]),
    "spike": ("Prepare a disposable prototype for feedback.", ("design.md", "Prototype"), ["prototype_snapshot"]),
    "gate_spike": ("Request a decision on the prototype.", GATE, ["prototype_snapshot", "operator_decision"]),
    "contract": ("Draft the interface in the agreed contract paths.", ("design.md", "Contract"), ["contract_hash"]),
    "gate_contract": ("Request a decision on the interface.", GATE, ["contract_hash", "operator_decision"]),
    "spec": ("Write the requirements and scope in the agreed spec paths.", ("design.md", "Specification"), ["spec_hash"]),
    "spec_review": ("Check the specification and resolve objections.", REVIEW, ["spec_hash", "reports", "verdict"]),
    "gate_a": ("Request a decision on the reviewed specification.", GATE, ["spec_hash", "operator_decision"]),
    "red": ("Prove the target assertion fails on the original code.",
            ("work.md", "RED"), ["test_id", "test_hash", "expected_failure"]),
    "implement": ("Implement the agreed behavior without editing tests.", ("work.md", "Implementation"), ["product_diff", "snapshot"]),
    "tests": ("Cover the agreed behavior without weakening assertions.", ("work.md", "Tests"), ["test_diff", "snapshot"]),
    "green": ("Run all checks and verify required results.",
              ("work.md", "GREEN"), ["snapshot", "required_checks_passed"]),
    "review": ("Review the checked snapshot independently, including untracked files.",
               REVIEW, ["snapshot", "reports", "verdict"]),
    "gate_b": ("Present the evidence and request an explicit publication decision.",
               GATE, ["green", "review", "snapshot", "operator_decision"]),
    "publish": ("Have the operator publish or verify the approved change.",
                ("publication.md", "Publication"), ["gate_b", "pushed_sha", "mr_id"]),
    "ci": ("Verify all required jobs for the published commit.",
           ("ci.md", "CI"), ["pushed_sha", "ci_status"]),
    "blocked": ("Stop and ask the operator how to proceed.", RECOVERY, ["reason"]),
    "done": ("Report CI, merge and delivery status separately.", ("completion.md", "Completion"), ["ci_status", "delivery_status"]),
    "aborted": ("Stop work and preserve the checkout.", RECOVERY, ["journal"]),
}


def orchestrator(state, view):
    """Use the effective actions after budget and evidence restrictions."""
    step = state["step"]
    goal, (file, section), proof = STEPS[step]
    roles = ["orchestrator"]
    if view.get("task_budget", {}).get("paused"):
        goal = "Stop and resolve the budget pause with the operator."
        file, section = "recovery.md", "Task budget"
        roles, proof = ["operator"], ["task_budget"]
    elif "main_confirmation_required" in view.get("evidence_blockers", []):
        goal = "Pause and ask the operator to review the main checkout independently."
        file, section = RECOVERY
        roles, proof = ["operator"], ["main_baseline"]
    elif "workspace_unavailable" in view.get("evidence_blockers", []):
        goal, roles, proof = "Pause and verify access to both checkouts.", ["operator"], ["evidence_blockers"]
        file, section = RECOVERY
    elif step in core.TERMINAL:
        roles = []
    elif step == "blocked":
        roles = ["operator"]
    elif state.get("mode") == "shadow":
        goal, roles, proof = "Simulate this transition without executing work.", [], ["observation"]
    elif step in core.GATES:
        if view.get("evidence_blockers"):
            goal, proof = "Resolve the evidence blockers before requesting approval.", ["evidence_blockers"]
        else:
            roles = ["operator"]
    elif step in WRITERS:
        if state["route"] != "light":
            roles = [WRITERS[step]]
        if state.get("owners"):
            goal = "Address the assigned corrections. " + goal
    elif step in ("spec_review", "review"):
        roles = core.reviewers(state)
        counter = "spec_review" if step == "spec_review" else "code_review"
        if state["cycles"][counter]:
            goal += " Compare prior findings and inspect all changes since the last review."
    elif step == "green":
        roles = ["engine"]
        if state["spec_order"] == "tests-first":
            proof = [*proof, "regression_passed"]
    elif step == "publish":
        if view.get("auto_publish"):
            goal = "Use ship for the authorized plan and follow CI."
        else:
            roles = ["operator"]
    elif step == "ci" and "fix_ci" in view["expected"]:
        goal = "Diagnose the failed jobs before assigning any code fix."
        file, section = "ci.md", "Diagnosis"
    return dict(goal=goal, path=str(ROOT / "skills/deliver/references" / file), section=section,
                required_roles=roles, required_evidence=list(proof), actions=list(view["expected"]))


def worker(state, agent):
    """A role can deliver an artifact, never submit workflow events."""
    step = state["step"]
    if WRITERS.get(step) == agent:
        goal = STEPS[step][0]
        proof = ["product_diff"] if step == "implement" else ["test_diff", "test_ids"]
        if step == "red":
            goal = "Write the regression test and identify its intended assertion failure."
    elif agent in core.reviewers(state) and agent != "deliver-spec-linter":
        goal = "Review the assigned scope independently and write only your own JSON report."
        proof = ["report_path", "report_fields", "verdict", "issues"]
    else:
        raise ValueError("role_not_allowed_at_step")
    return dict(goal=goal, path=str(ROOT / "agents" / (agent + ".md")),
                required_roles=[agent], required_evidence=proof, actions=[])
