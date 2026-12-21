"""Matrix of legal and rejected transitions, independent of IO or model output."""
import json
import unittest
from copy import deepcopy

from deliver_engine import core


def advance(s, **overrides):
    step = s["step"]
    event = dict(type=step, flow_id="flow", snapshot="tree", spec_hash="plan",
                 base="base", contract_hash="api")
    if step in core.GATES:
        event.update(type="approve", gate=step, trusted=True)
    elif step in ("review", "spec_review"):
        event.update(verdict="NO_OBJECTIONS", reviewers=core.reviewers(s))
    elif step == "red":
        event.update(expected_failure=True)
    elif step == "green":
        event.update(passed=True)
    elif step == "publish":
        event.update(type="published", pushed_sha="a" * 40, mr_id="8")
    elif step == "ci":
        event.update(sha=s["pushed_sha"], status="success")
    event.update(overrides)
    return core.apply(s, event)


def until(s, step):
    for _ in range(20):
        if s["step"] == step:
            return s
        s = advance(s)
    raise AssertionError((step, s))


def start(route="spec", klass="major", order="tests-first"):
    return core.initial(route, klass, order, "flow")


class Transitions(unittest.TestCase):
    def test_non_code_failure_waits_for_diagnosis(self):
        for kind in ("infrastructure", "flaky", "unknown"):
            state = advance(until(start(), "ci"), status="failed", failure_kind=kind)
            self.assertEqual(state["step"], "ci")
            self.assertNotIn("follow_up", state)
            self.assertEqual(advance(state)["step"], "done")
            self.assertEqual(advance(state, type="fix_ci")["step"], "implement")
        retry = advance(until(start(), "ci"), status="failed", failure_kind="code")
        self.assertEqual(retry["step"], "implement")

    def test_routes(self):
        for route, prefix, classes in [
            ("light", [], ["patch"]),
            ("spec", ["spec", "spec_review", "gate_a"], ["minor", "major"]),
            ("contract-first", ["contract", "gate_contract", "spec", "spec_review", "gate_a"], ["major"]),
            ("prototype-first", ["spike", "gate_spike", "spec", "spec_review", "gate_a"], ["minor", "major"]),
        ]:
            for klass in ("patch", "minor", "major"):
                for order, pair in [("tests-first", ["red", "implement"]),
                                    ("code-first", ["implement", "tests"])]:
                    with self.subTest(route=route, klass=klass, order=order):
                        if klass not in classes:
                            with self.assertRaisesRegex(ValueError, "invalid_class"):
                                start(route, klass, order)
                            continue
                        s = start(route, klass, order)
                        for step in prefix + pair + ["green", "review", "gate_b", "publish", "ci"]:
                            self.assertEqual(step, s["step"])
                            before = deepcopy(s)
                            with self.assertRaisesRegex(ValueError, "unexpected_event"):
                                advance(s, type="published" if step != "publish" else "implement")
                            with self.assertRaisesRegex(ValueError, "unexpected_event"):
                                advance(s, type="unknown")
                            self.assertEqual(advance(s, type="abort")["step"], "aborted")
                            resumed = json.loads(json.dumps(s))
                            self.assertEqual(core.expected(s), core.expected(resumed))
                            self.assertEqual(advance(s), advance(resumed))
                            self.assertEqual(s, before)
                            s = advance(s)
                        self.assertEqual(s["step"], "done")
                        self.assertEqual(core.expected(s), [])

    def test_gates(self):
        for route, gate, redo in [("spec", "gate_a", "spec"), ("spec", "gate_b", "implement"),
                                  ("prototype-first", "gate_spike", "spike"),
                                  ("contract-first", "gate_contract", "contract")]:
            with self.subTest(gate=gate):
                s = until(start(route), gate)
                self.assertEqual(s["gates"][gate], "waiting")
                for invalid in [dict(trusted=False), dict(gate="other"), dict(flow_id="other"),
                                dict(snapshot="new"), dict(spec_hash="other"), dict(base="other")]:
                    with self.assertRaises(ValueError):
                        advance(s, **invalid)
                rejected = advance(s, type="reject")
                self.assertEqual(rejected["step"], redo)
                self.assertNotIn(gate, rejected["approvals"])
                repeated = until(rejected, gate)
                self.assertEqual(advance(repeated)["step"], advance(s)["step"])

    def test_stale_evidence(self):
        s = until(start("contract-first"), "publish")
        for field in ("snapshot", "spec_hash", "contract_hash", "base"):
            with self.assertRaises(ValueError):
                advance(s, **{field: "changed"})
        for key, step, revoked in [
            ("snapshot", "green", ["gate_b"]),
            ("spec_hash", "spec", ["gate_a", "gate_b"]),
            ("contract_hash", "contract", ["gate_contract", "gate_a", "gate_b"]),
        ]:
            stale = advance(s, type="invalidate", **{key: "changed"})
            self.assertEqual(stale["step"], step)
            self.assertEqual(sorted(set(s["approvals"]) - set(stale["approvals"])), sorted(revoked))
        del s["approvals"]["gate_b"]
        with self.assertRaisesRegex(ValueError, "approval_required"):
            advance(s)

    def test_invalidate_never_skips_red_or_gates(self):
        red = until(start(), "red")
        for state in (red, advance(red)):
            reset = advance(state, type="invalidate", snapshot="changed")
            self.assertEqual(reset["step"], "red")
            self.assertNotIn("red_evidence", reset)
            with self.assertRaisesRegex(ValueError, "unexpected_event"):
                advance(reset, type="green", passed=True)
        published = until(red, "publish")
        reset = advance(published, type="invalidate", spec_hash="revised")
        self.assertEqual(reset["step"], "spec")
        self.assertNotIn("red_evidence", reset)
        self.assertNotIn("gate_a", reset["approvals"])
        self.assertNotIn("gate_b", reset["approvals"])
        reviewed = advance(published, type="invalidate", snapshot="changed")
        self.assertEqual(reviewed["step"], "green")
        self.assertNotIn("gate_b", reviewed["approvals"])
        for key in ["red_evidence", "gate_a"]:
            broken = deepcopy(reviewed)
            if key == "gate_a":
                del broken["approvals"]["gate_a"]
            else:
                del broken[key]
            for kind in ("invalidate", "green"):
                with self.assertRaisesRegex(ValueError, "red_required|approval_required"):
                    advance(broken, type=kind)

    def test_red_and_reviews(self):
        s = until(start(), "red")
        with self.assertRaisesRegex(ValueError, "red_required"):
            advance(s, expected_failure=False)
        for step in ["spec_review", "review"]:
            review = until(start(), step)
            self.assertEqual(len(core.reviewers(review)), 2)
            for role in core.reviewers(review):
                with self.assertRaisesRegex(ValueError, "reviewer_missing"):
                    advance(review, reviewers=[role])
            with self.assertRaisesRegex(ValueError, "stale_snapshot"):
                advance(review, snapshot="changed")
            with self.assertRaisesRegex(ValueError, "invalid_verdict"):
                advance(review, verdict="OK")
        for klass in ("minor", "major"):
            review = until(start(klass=klass), "review")
            self.assertIn("deliver-correctness-reviewer", core.reviewers(review))
            self.assertEqual("deliver-code-reviewer" in core.reviewers(review), klass == "major")

    def test_cycles_and_routing(self):
        for step, payload, retry in [
            ("spec_review", dict(verdict="OBJECTIONS"), "spec"),
            ("green", dict(passed=False, owner="tester"), "tests"),
            ("review", dict(verdict="OBJECTIONS", owners=["tester"]), "tests"),
            ("review", dict(verdict="OBJECTIONS", owners=["implementer", "tester"]), "implement"),
        ]:
            with self.subTest(step=step, payload=payload):
                s = start()
                for attempt in range(1, 4):
                    restored = json.loads(json.dumps(until(s, step)))
                    s = advance(restored, **payload)
                    if attempt < 3:
                        self.assertEqual(s["step"], retry)
                        if retry == "implement":
                            self.assertEqual(advance(s)["step"], "tests")
                        if retry != "spec":
                            self.assertEqual(advance(until(s, "tests"))["step"], "green")
                self.assertEqual(s["step"], "blocked")
                self.assertEqual(core.expected(s), ["abort"])

    def test_ci(self):
        s = until(start(), "ci")
        for status in ("manual", "skipped", "canceled", "error", "timeout", "running", "pending"):
            self.assertEqual(advance(s, status=status)["step"], "ci")
        with self.assertRaisesRegex(ValueError, "stale_ci"):
            advance(s, sha="stale")
        s["publication"] = {"mr_id": "8"}
        retry = advance(s, status="failed")
        self.assertNotIn("publication", retry)
        self.assertEqual(retry["step"], "implement")
        self.assertNotIn("gate_b", retry["approvals"])
        retry = until(retry, "gate_b")
        self.assertEqual(advance(until(retry, "ci"), status="failed")["step"], "blocked")
