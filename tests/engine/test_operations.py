"""Revision-bound technical runs in an isolated linked worktree."""
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from harness import Sandbox
from deliver_engine import actions, checks, operations, store, workflow
from deliver_engine.workspace import ROOT

BIN = ROOT / "bin/deliver-engine"


class OperationsTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        data = Path(".agents/deliver")
        data.mkdir(parents=True)
        (data / "plan.md").write_text("confirmed plan")
        cfg = data / "config.json"
        cfg.write_text(json.dumps(dict(product=["product"], tests=["test.py"],
                                       test=[sys.executable, "-B", "test.py"], expected_failure="broken")))
        self.start = json.loads(subprocess.check_output([
            BIN, "init", "--host", "test", "--config", cfg, "--base", "main", "--forge", "github",
            "--route", "light", "--class", "patch", "--order", "tests-first", "--data-class", "fixture"]))
        Path("test.py").write_text('from pathlib import Path\nassert Path("product").read_text()=="fixed", "broken"')

    @staticmethod
    def args(s, name="batch"):
        return operations.Run(flow=s["flow_id"], rev=s["revision"], id=name, shadow=False, polls=3)

    def green(self, product):
        red = operations.compact(operations.run(self.args(self.start)))
        self.assertTrue(red["expected_failure"])
        self.assertNotIn("failed_checks", red)
        self.assertEqual(red["step"], "implement")
        Path("product").write_text(product)
        return json.loads(subprocess.check_output([
            BIN, "event", "implement", "--flow", red["flow_id"], "--rev", str(red["revision"]), "--id", "impl"]))

    def test_run_shares_only_the_pre_command_inspection(self):
        request = self.args(self.start)
        with patch.object(actions, "inspect", wraps=actions.inspect) as inspect, \
             patch.object(operations, "inspect", side_effect=AssertionError("duplicate preflight")):
            result = operations.run(request)
            self.assertEqual(inspect.call_count, 2)
            self.assertEqual(result["git"]["changed_since_event"], ["test.py"])
            self.assertTrue(operations.run(request)["duplicate"])
            self.assertEqual(inspect.call_count, 2)

    def test_compact_cli_and_event_use_the_same_journal(self):
        binding = ["--flow", self.start["flow_id"], "--rev", str(self.start["revision"]), "--id", "red-check"]
        git = json.loads(subprocess.check_output([BIN, "git-check"]))
        self.assertTrue(git["git"]["main_unchanged"])
        red = json.loads(subprocess.check_output([BIN, "--compact", "run", *binding]))
        self.assertEqual(red["step"], "implement")
        retry = json.loads(subprocess.check_output([BIN, "event", "red", *binding]))
        self.assertTrue(retry["duplicate"])
        self.assertNotIn("journal", json.loads(subprocess.check_output([BIN, "status", "--compact"])))
        self.assertIn("journal", json.loads(subprocess.check_output([BIN, "status"])))
        invalid = subprocess.run([BIN, "run", "--compact", *binding, "--polls", "241"], capture_output=True)
        self.assertEqual(invalid.returncode, 1)
        self.assertEqual(json.loads(invalid.stderr)["reason"], "invalid_run_options")

    def test_batch_checks_review_binding_and_replay(self):
        s = self.green("fixed")
        args = self.args(s, "green-check")
        result = operations.run(args)
        brief = operations.compact(result)
        self.assertEqual(brief["step"], "review")
        self.assertEqual(brief["reports"], result["reports"])
        self.assertEqual(brief["report_fields"]["snapshot"], result["snapshot"])
        self.assertTrue(Path(brief["last_checks"]["test"]["log"]).exists())
        with patch.object(actions, "execute", side_effect=AssertionError):
            for original in (self.args(self.start), args):
                self.assertTrue(operations.run(original)["duplicate"])
            with self.assertRaisesRegex(ValueError, "stale_revision"):
                operations.run(self.args(s, "other"))
            with self.assertRaisesRegex(ValueError, "conflicting_event_id"):
                operations.run(self.args(s))
            self.assertEqual(operations.run(self.args(result, "stop"))["operation"], "inspect")
        self.assert_main_intact()

    def test_failed_checks_preserve_evidence_without_log_content(self):
        result = operations.compact(operations.run(self.args(self.green("still broken"), "green-check")))
        self.assertEqual(result["failed_checks"], ["test"])
        self.assertIn("broken", Path(result["last_checks"]["test"]["log"]).read_text())
        self.assertNotIn("broken", json.dumps(result))
        state = store.load(store.STATE)
        compact = operations.compact(state)
        self.assertNotIn("journal", compact)
        self.assertNotIn("config", compact)
        self.assertLess(len(json.dumps(compact)), len(json.dumps(state)) // 2)

    def test_read_only_git_and_scope(self):
        before = store.STATE.read_bytes()
        git = operations.git_check()["git"]
        self.assertTrue(git["main_unchanged"])
        self.assertEqual(git["changed_since_event"], ["test.py"])
        Path("product").write_text("forbidden")
        with self.assertRaisesRegex(ValueError, "outside_scope:product"):
            operations.run(self.args(self.start))
        (self.main / "product").write_text("external edit")
        with self.assertRaisesRegex(ValueError, "main_checkout_changed:product"):
            operations.git_check()
        self.assertEqual(store.STATE.read_bytes(), before)

    def test_missing_red_and_timeout(self):
        Path("test.py").write_text("pass")
        with self.assertRaisesRegex(ValueError, "expected_failure_missing") as ex:
            operations.run(self.args(self.start))
        self.assertTrue(Path(operations.error(ex.exception)["log"]).exists())
        self.assertEqual(store.load(store.STATE)["revision"], self.start["revision"])
        error = operations.error(subprocess.TimeoutExpired(["private command"], 1))
        self.assertEqual(error, {"accepted": False, "reason": "command_timeout"})

    def test_timeout_preserves_partial_log(self):
        state = store.load(store.STATE)
        timeout = subprocess.TimeoutExpired(["private command"], 1, output=b"partial")
        with patch.object(checks.subprocess, "run", side_effect=timeout), self.assertRaises(ValueError) as ex:
            checks.commands(state, red=True)
        result = operations.error(ex.exception)
        self.assertIn("command_timeout", result["reason"])
        self.assertNotIn("private command", result["reason"])
        self.assertEqual(Path(result["log"]).read_bytes(), b"partial")
        self.assertEqual(store.load(store.STATE)["revision"], state["revision"])

    def test_ci_wait_yields_once_without_publishing(self):
        s = store.load(store.STATE)
        s["step"] = "ci"
        def observe(state, event):
            self.assertEqual(event.type, "ci")
            s["revision"] += 1
            return dict(revision=s["revision"], ci_status="running")
        with patch.object(store, "load", return_value=s), patch.object(workflow, "event_locked", side_effect=observe), \
                patch.object(workflow.time, "sleep") as sleep:
            result = operations.run(self.args(s))
            self.assertEqual(result["observations"], 3)
            self.assertEqual(sleep.call_count, 2)
        s["step"] = "publish"
        with patch.object(store, "load", return_value=s), patch.object(operations, "_checked", return_value={}), \
                patch.object(workflow, "view", return_value={}), patch.object(workflow, "ship", side_effect=AssertionError):
            self.assertEqual(operations.run(self.args(s))["operation"], "inspect")

    def test_compact_gate_preserves_decisions(self):
        gate = dict(flow_id="abc", revision=7, step="gate_b", expected=["approve", "reject"],
                    chat_replies={"approve": "exact text"}, publication_plan={"labels": ["release"]},
                    snapshot="sha", analysis={"warnings": ["review required"]}, cycles={"green_loop": 1})
        self.assertEqual(operations.compact(gate), gate)
