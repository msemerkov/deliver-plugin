"""Step guidance must follow the live engine, including retries and stops."""
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from harness import Sandbox
from deliver_engine import core, instructions, store
from deliver_engine.workspace import DATA, ROOT
from test_core import advance, start, until

BIN = ROOT / "bin/deliver-engine"


class StepMatrix(unittest.TestCase):
    def check(self, state):
        expected = core.expected(state)
        guide = instructions.orchestrator(state, dict(expected=expected))
        self.assertEqual(guide["actions"], expected)
        self.assertTrue(guide["goal"])
        self.assertTrue(guide["required_evidence"])
        path = Path(guide["path"])
        self.assertEqual(path.parent, ROOT / "skills/deliver/references")
        self.assertIn("## " + guide["section"], path.read_text().splitlines())
        self.assertEqual(guide, instructions.orchestrator(json.loads(json.dumps(state)), dict(expected=expected)))
        step = state["step"]
        roles = guide["required_roles"]
        if state.get("mode") == "shadow" or step in core.TERMINAL:
            required = []
        elif step in ("spec_review", "review"):
            required = (["deliver-spec-linter"] if step == "spec_review"
                        else ["deliver-correctness-reviewer"])
            if state["class"] == "major":
                required.append("deliver-spec-reviewer" if step == "spec_review" else "deliver-code-reviewer")
            self.assertEqual(core.reviewers(state), required)
        elif step in core.GATES or step in ("blocked", "publish"):
            required = ["operator"]
        elif step in ("implement", "tests", "red") and state["route"] != "light":
            required = ["deliver-implementer" if step == "implement" else "deliver-tester"]
        elif step == "green":
            required = ["engine"]
        else:
            required = ["orchestrator"]
        self.assertEqual(roles, required, step)
        for role in required:
            if not role.startswith("deliver-") or role == "deliver-spec-linter":
                continue
            worker = instructions.worker(state, role)
            source = ROOT / "agents" / (role + ".md")
            self.assertEqual(Path(worker["path"]), source)
            self.assertIn("name: " + role, source.read_text().split("---", 2)[1].splitlines())
            self.assertEqual(worker["required_roles"], [role])
            self.assertTrue(worker["goal"])
            self.assertTrue(worker["required_evidence"])
            self.assertEqual(worker["actions"], [])
        return guide

    def test_missing_guide_and_incompatible_reviewer(self):
        state = until(start(), "review")
        guide = instructions.orchestrator(state, {"expected": core.expected(state)})
        bad_path = str(ROOT / "skills/deliver/references/missing.md")
        with patch.object(instructions, "orchestrator", return_value=dict(guide, path=bad_path)):
            with self.assertRaises(FileNotFoundError):
                self.check(state)
        # Even if the engine and its guide drift together, major needs both reviewers.
        with patch.object(core, "reviewers", return_value=["deliver-correctness-reviewer"]):
            with self.assertRaisesRegex(AssertionError, "deliver-code-reviewer"):
                self.check(state)

    def test_routes_retries_and_stop(self):
        for route, classes in core.CLASSES.items():
            for klass in classes:
                for order in ("code-first", "tests-first"):
                    with self.subTest(route=route, klass=klass, order=order):
                        state = start(route, klass, order)
                        while state["step"] != "done":
                            self.check(state)
                            self.check(advance(state, type="abort"))
                            if state["step"] in core.GATES:
                                self.check(advance(state, type="reject"))
                            state = advance(state)
                        self.check(state)
                        state = until(start(route, klass, order), "review")
                        for i in range(3):
                            self.check(state)
                            state = advance(state, verdict="OBJECTIONS", owners=["tester", "implementer"])
                            if i < 2:
                                self.check(state)
                                self.check(advance(state))
                                state = until(state, "review")
                        self.assertEqual(state["step"], "blocked")
                        self.assertEqual(self.check(state)["actions"], ["abort"])

    def test_loading_boundaries(self):
        skill = ROOT / "skills/deliver"
        entry = (skill / "SKILL.md").read_text()
        self.assertLess(entry.index("docs/legacy-workflow.md"), entry.index("references/intake.md"))
        self.assertIn("Gate B", entry)
        self.assertIn("exclusively", entry)
        self.assertNotIn("references/", (ROOT / "docs/legacy-workflow.md").read_text())
        for file in (skill / "SKILL.md", skill / "references/intake.md", skill / "references/setup.md"):
            for deferred in ("ship --flow", "event fix_ci", "references/ci.md", "reconcile --dry-run"):
                self.assertNotIn(deferred, file.read_text())
        paused = instructions.orchestrator(start(), {"expected": [], "task_budget": {"paused": True}})
        self.assertEqual(Path(paused["path"]), skill / "references/recovery.md")
        self.assertIn("## " + paused["section"], Path(paused["path"]).read_text().splitlines())
        for gate in core.GATES:
            self.assertEqual(instructions.STEPS[gate][1][0], "gates.md")
        guide = self.check(until(start("light", "patch"), "gate_b"))
        gates = Path(guide["path"]).read_text()
        for term in ("Gate B", "evidence", "blockers", "publication_plan", "chat_prompts", "sync-chat"):
            self.assertIn(term, gates)

    def test_shadow_and_terminal_instructions(self):
        s = dict(start(), mode="shadow")
        self.assertEqual(self.check(s)["required_roles"], [])
        self.assertEqual(self.check(s)["required_evidence"], ["observation"])
        for step in core.TERMINAL:
            guide = self.check(dict(s, step=step))
            self.assertEqual(guide["actions"], [])
            self.assertNotIn("Simulate", guide["goal"])

    def test_ci_recovery(self):
        s = until(start(), "ci")
        failed = advance(s, status="failed", failure_kind="unknown")
        self.assertIn("fix_ci", self.check(failed)["actions"])
        follow_up = advance(failed, type="fix_ci")
        self.check(follow_up)
        self.check(until(follow_up, "gate_b"))


class Dispatch(Sandbox):
    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        DATA.mkdir(parents=True)
        (DATA / "plan.md").write_text("approved")
        (DATA / "profile.md").write_text("private profile")
        self.cfg = DATA / "config.json"
        self.cfg.write_text(json.dumps(dict(product=["product"], tests=["test.py"], test=["true", "private-arg"])))

    def cmd(self, *args):
        return json.loads(subprocess.check_output([BIN, *args]))

    def test_same_guide_after_resume_and_isolated_worker(self):
        state = self.cmd("init", "--route", "light", "--config", self.cfg, "--base", "main")
        for step in ("implement", "tests", "green", "review"):
            self.assertEqual(state["step"], step)
            expected = state["instructions"]
            for cmd in ("next", "resume", "handoff"):
                for flags in ([], ["--compact"]):
                    result = self.cmd(*flags, cmd)
                    self.assertEqual(result["instructions"], expected)
                    self.assertEqual(result["expected"], expected["actions"])
            if step != "green":
                role = dict(implement="implementer", tests="tester", review="correctness-reviewer")[step]
                brief = self.cmd("handoff", "--role", role)
                mini = self.cmd("--compact", "handoff", "--role", role)
                saved = json.loads(Path(mini["pointer"]["handoff_path"]).read_text())
                for view in (brief, mini, saved):
                    guide = view["instructions"]
                    self.assertEqual(guide, brief["instructions"])
                    self.assertEqual(guide["actions"], [])
                    self.assertEqual(guide["required_roles"], ["deliver-" + role])
                    self.assertEqual(guide["path"], brief["role_path"])
                    self.assertTrue(Path(guide["path"]).is_file())
                    self.assertNotIn("private-arg", json.dumps(view))
                    for field in ("expected", "state_path", "gates", "chat_replies", "publication_plan", "reports"):
                        self.assertNotIn(field, view)
            if step == "review":
                break
            if step in ("implement", "tests"):
                Path("product" if step == "implement" else "test.py").write_text("updated")
            state = self.cmd("event", step, "--flow", state["flow_id"], "--rev", str(state["revision"]), "--id", step)
        self.assertNotIn("instructions", store.load(store.STATE))
        self.assert_main_intact()
