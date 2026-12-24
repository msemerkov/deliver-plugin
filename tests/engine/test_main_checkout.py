"""Rebase only the operator's checkout, on a fresh, explicit decision."""
import io
import json
import os
from pathlib import Path
from unittest.mock import Mock, patch

from harness import Sandbox
import test_cli
import test_schema
from deliver_engine import cli, operations, store, workspace


class MainCheckout(Sandbox):
    cmd = test_cli.CommandTests.cmd
    start = test_cli.CommandTests.start
    args = test_cli.CommandTests.args
    reports = test_cli.CommandTests.reports

    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        self.data = self.wt / workspace.DATA
        self.data.mkdir(parents=True)
        (self.data / "plan.md").write_text("approved plan")
        self.config = self.data / "config.json"
        self.cfg = dict(product=["product"], tests=["test.py"], test=["true"])
        self.user = self.main / "product"

    def begin(self, **options):
        self.config.write_text(json.dumps(dict(self.cfg, **options)))
        self.flow = self.start()["flow_id"]
        self.user.write_text("private change")

    def decide(self, answer, rev=0):
        from deliver_engine import main_checkout
        return main_checkout.review(flow=self.flow, rev=rev, confirm=answer)

    def test_strict_default_and_invalid_mode(self):
        self.begin()
        self.cmd("git-check", error="main_checkout_changed:product")
        with self.assertRaisesRegex(ValueError, "main_checkout_strict"):
            self.decide(lambda _: "approve")
        with self.assertRaisesRegex(ValueError, "invalid_main_checkout"):
            workspace.config_check(dict(self.cfg, main_checkout="unknown"))

    def test_review_and_resume_with_pending_agent_edit(self):
        self.begin(main_checkout="interactive")
        old = store.load(store.STATE)
        Path("product").write_text("agent")
        (self.main / "new").write_text("private change")
        (self.main / ".gitignore").unlink()
        self.git("add", "product", cwd=self.main)
        self.cmd("--compact", "git-check", error="review-main")
        answer = Mock(return_value="approve")
        self.decide(answer)
        preview = answer.call_args.args[0]
        self.assertEqual(preview["files"], {"added": ["new"], "deleted": [".gitignore"], "modified": ["product"]})
        self.assertIn("index", preview)
        self.assertNotIn("private change", json.dumps(preview))
        state = store.load(store.STATE)
        self.assertEqual(state["before"], old["before"])
        self.assertEqual(state["journal"][-1]["source"], "operator")
        self.assertEqual(state["journal"][-1]["evidence"]["decision"], "approve")
        self.assertEqual(operations.git_check()["git"]["changed_since_event"], ["product"])
        self.assertEqual(self.cmd(*self.args(state))["step"], "tests")
        self.assertEqual(self.user.read_text(), "private change")
        self.user.write_text("again")
        self.cmd("git-check", error="review-main")

    def test_no_terminal_reject_and_stale_request(self):
        self.begin(main_checkout="interactive")
        binding = ["review-main", "--flow", self.flow, "--rev", "0"]
        saved = store.STATE.read_bytes()
        self.cmd(*binding, error="operator_terminal_required")
        self.cmd("--shadow", *binding, error="enforce_only")
        with self.assertRaises(ValueError):
            self.decide(lambda _: None)
        self.assertEqual(saved, store.STATE.read_bytes())
        self.assertTrue(self.decide(lambda _: "reject")["paused"])
        self.assertEqual(store.load(store.STATE)["journal"][-1]["evidence"]["decision"], "reject")
        self.cmd("git-check", error="review-main")
        paused = self.cmd("--compact", "next")
        self.assertEqual(paused["expected"], ["abort"])
        self.assertEqual(paused["diagnostic"]["next_action"], "review-main")
        self.assertEqual(paused["instructions"]["required_roles"], ["operator"])
        handoff = self.cmd("--compact", "handoff")
        self.assertEqual(handoff["expected"], ["abort"])
        self.assertEqual(handoff["instructions"], paused["instructions"])
        self.cmd(*binding, error="stale_revision")
        self.decide(lambda _: "approve", 1)
        self.cmd("git-check")

    def test_changes_during_prompt_and_agent_scope(self):
        self.begin(main_checkout="interactive")
        saved = store.STATE.read_bytes()
        for path in (self.user, Path("product"), self.data / "plan.md"):
            original = path.read_text()
            def edit(_):
                path.write_text("late edit")
                return "approve"
            with self.assertRaisesRegex(ValueError, "main_preview_changed"):
                self.decide(edit)
            path.write_text(original)
        Path("test.py").write_text("forbidden")
        with self.assertRaisesRegex(ValueError, "outside_scope"):
            self.decide(lambda _: self.fail("unexpected prompt"))
        self.assertEqual(saved, store.STATE.read_bytes())

    def test_independent_gate_b_proof(self):
        self.begin(main_checkout="interactive")
        self.user.write_text("unsaved user edits")
        Path("product").write_text("fixed")
        state = self.cmd(*self.args(self.cmd("next")))
        Path("test.py").write_text("test")
        state = self.cmd(*self.args(state))
        state = self.cmd(*self.args(state))
        for step in ("review", "gate_b"):
            self.assertEqual(state["step"], step)
            self.user.write_text(step)
            if step == "gate_b":
                self.assertEqual(self.cmd("next")["diagnostic"]["next_action"], "review-main")
            self.decide(lambda _: "approve", state["revision"])
            state = self.cmd("next")
            if step == "review":
                self.reports(state)
                state = self.cmd(*self.args(state))
        self.assertEqual(self.cmd("evidence")["blockers"], [])
        self.assertIn("approve", state["expected"])
        if test_schema.VALIDATOR:
            test_schema.VALIDATOR.validate(json.loads(store.STATE.read_text()))

    def test_parallel_decision_and_index_only_change(self):
        self.begin(main_checkout="interactive")
        self.user.write_text("unsaved user edits")
        self.git("add", "product", cwd=self.main)
        def concurrent(preview):
            self.assertIn("index", preview)
            self.assertFalse(any(preview["files"].values()))
            self.decide(lambda _: "reject")
            return "approve"
        with self.assertRaisesRegex(ValueError, "main_preview_changed"):
            self.decide(concurrent)
        self.assertEqual(store.load(store.STATE)["revision"], 1)
        self.cmd("git-check", error="review-main")

    def test_operator_prompt(self):
        terminal = io.StringIO()
        terminal.isatty = lambda: True
        preview = {"files": ["bad\x1b[2J"]}
        with patch("sys.stdin", terminal), patch("sys.stderr", terminal):
            for value in ("", "approve", "approve wrong"):
                with patch("builtins.input", return_value=value), self.assertRaises(ValueError):
                    cli.confirm_main(preview)
            with patch("builtins.input", return_value="approve " + workspace.digest(preview)[:12]):
                self.assertEqual(cli.confirm_main(preview), "approve")
        self.assertNotIn("\x1b", terminal.getvalue())

    def gate(self, **options):
        self.config.write_text(json.dumps(dict(self.cfg, main_checkout="interactive", message="fix", **options)))
        state = self.start()
        self.flow = state["flow_id"]
        Path("product").write_text("fixed")
        for kind in ("implement", "tests", "green", "review"):
            if kind == "review":
                self.reports(state)
            state = self.cmd(*self.args(state, kind))
        self.assertEqual(state["step"], "gate_b")
        return state

    def transition(self, kind):
        from deliver_engine import actions, workflow
        rev = store.load(store.STATE)["revision"]
        return workflow.event(actions.Event(self.flow, rev, "fixture-" + str(rev), kind),
                              confirm=lambda *_: None)

    def test_gate_b_concurrent_edits_require_invalidation(self):
        gate = self.gate()
        self.user.write_text("late main")
        Path("product").write_text("late product")
        Path("unrelated").write_text("outside")
        with self.assertRaisesRegex(ValueError, "outside_scope"):
            self.decide(lambda _: self.fail("unexpected prompt"), gate["revision"])
        Path("unrelated").unlink()
        self.decide(lambda _: "approve", gate["revision"])
        self.assertEqual(store.load(store.STATE)["snapshot"], gate["snapshot"])
        self.assertNotIn("approve", self.cmd("next")["expected"])
        with self.assertRaises(ValueError):
            self.transition("approve")
        self.assertEqual(self.transition("invalidate")["step"], "green")
        self.assertEqual(Path("product").read_text(), "late product")
        self.assertEqual(self.user.read_text(), "late main")

    def test_main_change_after_publication_staging(self):
        from deliver_engine import publish
        self.gate()
        ready = self.transition("approve")
        original = publish._git

        def edit(*args):
            result = original(*args)
            if args[0] == "add":
                self.user.write_text("during staging")
            return result

        with patch.object(publish, "_git", edit), self.assertRaisesRegex(ValueError, "main_confirmation_required"):
            self.transition("published")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "product")
        staged = self.git("write-tree")
        product = self.wt / "product"
        approved = product.read_bytes()
        product.write_text("late edit")
        with self.assertRaisesRegex(ValueError, "HEAD_or_index_changed"):
            self.decide(lambda _: self.fail("unexpected prompt"), ready["revision"])
        product.write_bytes(approved)
        self.decide(lambda _: "approve", ready["revision"])
        self.assertEqual(self.git("write-tree"), staged)
        self.assertFalse(self.cmd("next")["auto_publish"])
        self.assertEqual(self.cmd("preflight")["step"], "publish")

    def failed_ci(self):
        from deliver_engine import publish

        def local(*_):
            self.git("commit", "-am", "fixture")
            return dict(pushed_sha=self.git("rev-parse", "HEAD"), mr_id="1")

        with patch.object(publish, "reconcile", local):
            self.transition("published")
        with patch.object(publish, "observe", return_value=dict(status="failed", failure_kind="unknown")):
            return self.transition("ci")

    def test_reconcile_after_main_decisions_in_ci(self):
        from deliver_engine import recovery
        self.gate()
        self.transition("approve")
        failed = self.failed_ci()
        self.user.write_text("user")
        refused = self.decide(lambda _: "reject", failed["revision"])
        self.decide(lambda _: "approve", refused["revision"])
        s = store.load(store.STATE)
        Path("product").write_text("new work")
        with self.assertRaisesRegex(ValueError, "published_worktree_changed"):
            recovery.refresh(s, dict(status="success"))
        Path("product").write_text("fixed")
        recovery.refresh(s, dict(status="success"))
        self.assertEqual(s["step"], "done")

    def test_reconcile_after_main_decision_before_publication(self):
        from deliver_engine import recovery
        self.gate()
        ready = self.transition("approve")
        self.user.write_text("user")
        self.decide(lambda _: "approve", ready["revision"])
        self.failed_ci()
        self.transition("fix_ci")
        s = store.load(store.STATE)
        recovery.refresh(s, dict(status="success"))
        self.assertEqual(s["step"], "done")
        self.assertEqual(s["gates"]["gate_b"], "approved")

    def test_budget_before_main_review(self):
        gate = self.gate(task_budget={"review_cycles": 1})
        self.user.write_text("user")
        saved = store.STATE.read_bytes()
        with self.assertRaisesRegex(ValueError, "task_budget_paused"):
            self.decide(lambda _: self.fail("unexpected prompt"), gate["revision"])
        self.assertEqual(store.STATE.read_bytes(), saved)

    def test_budget_expires_during_main_review(self):
        from datetime import datetime, timezone, timedelta
        self.begin(main_checkout="interactive", task_budget={"seconds": 60})
        saved = store.STATE.read_bytes()
        now = datetime.now(timezone.utc)
        with patch("deliver_engine.budget.datetime") as clock:
            clock.now.side_effect = [now, now + timedelta(seconds=61)]
            with self.assertRaisesRegex(ValueError, "task_budget_paused"):
                self.decide(lambda _: "approve")
        self.assertEqual(store.STATE.read_bytes(), saved)
