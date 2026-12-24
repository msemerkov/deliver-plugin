"""Actionable stops are read-only, revision-bound and safe to show."""
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from harness import Sandbox
from deliver_engine import operations, store
from deliver_engine.workspace import DATA, ROOT
import test_cli

BIN = ROOT / "bin/deliver-engine"


class Guidance(Sandbox):
    args = test_cli.CommandTests.args
    reports = test_cli.CommandTests.reports

    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        DATA.mkdir(parents=True)
        self.config = DATA / "config.json"
        (DATA / "plan.md").write_text("approved")

    def start(self, **options):
        cfg = dict(product=["product"], tests=["test.py"], expected_failure="broken",
                   test=[sys.executable, "-B", "test.py"], **options)
        self.config.write_text(json.dumps(cfg))
        return self.cmd("init", "--config", self.config, "--base", "main", "--route", "light",
                        "--order", "tests-first", "--host", "test")

    def cmd(self, *args, error=False):
        proc = subprocess.run([BIN, *args], capture_output=True, text=True)
        self.assertEqual(proc.returncode, int(error), (args, proc.stderr))
        message = proc.stderr if error else proc.stdout
        self.assertNotIn("private-value", message)
        if error or "diagnostic" in json.loads(message):
            self.assertNotIn(sys.executable, message)
        return json.loads(message)

    def both(self, *args, error=False):
        normal = self.cmd(*args, error=error)["diagnostic"]
        self.assertEqual(normal, self.cmd("--compact", *args, error=error)["diagnostic"])
        self.assertTrue(normal["hint"])
        return normal

    def test_red_retry_and_expiry(self):
        s = self.start()
        Path("test.py").write_text('print("token=private-value")')
        for attempt, flags in enumerate(([], ["--compact"]), 1):
            if attempt == 2:
                Path("test.py").write_text('raise ImportError("token=private-value")')
            reply = self.cmd(*flags, *self.args(s), error=True)
            note = reply["diagnostic"]
            self.assertEqual(note["reason"], "expected_failure_missing")
            self.assertEqual(note["next_action"], "red")
            self.assertEqual(note["attempt"], attempt)
            self.assertEqual(note["exit"], attempt - 1)
            self.assertEqual(note["evidence"], "deliver-engine evidence")
            self.assertTrue(Path(reply["log"]).is_file())
            before = store.STATE.read_bytes()
            self.assertEqual(self.both("next"), note)
            self.assertEqual(self.both("evidence"), note)
            self.assertEqual(before, store.STATE.read_bytes())
        self.assertEqual(self.cmd("resume")["diagnostic"], note)
        Path("test.py").write_text('assert False, "broken"')
        self.assertNotIn("diagnostic", self.cmd(*self.args(s)))
        self.assertNotIn("diagnostic", self.cmd("next"))

    def test_untrusted_attempt_cannot_supply_hints(self):
        self.start()
        Path("test.py").write_text("pass")
        s = store.load(store.STATE)
        self.cmd(*self.args(s), error=True)
        refusal = next(DATA.rglob("rejected.json"))
        refusal.write_text(json.dumps(dict(reason="token=private-value", step="red")))
        self.assertNotIn("diagnostic", self.cmd("next"))

    def test_missing_ci_observation(self):
        self.start()
        s = store.load(store.STATE)
        s.update(step="ci", pushed_sha="a"*40, mr_id="12", ci_status="running")
        s["journal"][-1]["next_step"] = "ci"
        store.append(s, "poll", "req", "sync_ci", "ci", "engine")
        s["journal"][-1]["evidence"] = dict(status="running", missing_checks=["unit", "token=private-value"])
        store.persist(s)
        note = self.both("next")
        self.assertEqual(note["reason"], "missing_checks")
        self.assertEqual(note["next_action"], "ci")
        self.assertEqual(self.cmd("next")["missing_checks"], ["unit", "[redacted]"])
        self.assertEqual(self.both("evidence"), note)
        s["journal"][-1]["evidence"] = dict(status="running")
        store.persist(s)
        self.assertNotIn("diagnostic", self.cmd("next"))

    def test_budget_unknown_and_reached(self):
        s = self.start(task_budget=dict(tokens=10))
        note = self.both("next")
        self.assertEqual(note["reason"], "usage_unavailable")
        self.assertEqual(note["next_action"], "refresh_usage")
        self.assertEqual(note["unavailable"], ["tokens"])
        self.assertEqual(self.both(*self.args(s), error=True), note)
        self.assertEqual(self.both("evidence"), note)
        state = store.load(store.STATE)
        state["config"]["task_budget"] = dict(seconds=1)
        state["journal"][0]["at"] = "2020-01-01T00:00:00Z"
        store.persist(state)
        note = self.both("next")
        self.assertEqual(note["reached"], ["seconds"])
        self.assertEqual(note["next_action"], "extend-budget")
        self.assertEqual(self.both("preflight", error=True), note)
        self.assertEqual(self.cmd("next")["expected"], ["abort"])

    def test_stale_gate(self):
        s = self.start()
        Path("test.py").write_text('assert open("product").read() == "fixed", "broken"')
        s = self.cmd(*self.args(s))
        Path("product").write_text("fixed")
        s = self.cmd(*self.args(s))
        s = self.cmd(*self.args(s))
        self.reports(s)
        s = self.cmd(*self.args(s))
        Path("product").write_text("changed")
        note = self.both("next")
        self.assertEqual(note["reason"], "stale_snapshot")
        self.assertEqual(note["next_action"], "invalidate")
        self.assertIn(note["next_action"], self.cmd("next")["expected"])
        self.assertNotIn("approve", self.cmd("next")["expected"])
        self.assertEqual(self.both("evidence"), note)
        self.assertEqual(self.both("preflight", error=True)["evidence"], "deliver-engine evidence")

        Path("token=private-value").write_text("unexpected")
        note = self.both("next")
        self.assertEqual((note["reason"], note["next_action"]), ("outside_scope", "evidence"))
        self.both("preflight", error=True)
        Path("token=private-value").unlink()
        (DATA / "plan.md").write_text("changed plan")
        note = self.both("next")
        self.assertEqual((note["reason"], note["next_action"]), ("new_intake_required", "evidence"))
        self.assertEqual(self.both("evidence"), note)

    def test_cli_sanitizes_subprocess_errors(self):
        for text in ("token=private-value", "outside_scope:token=private-value",
                     "command_timeout:program --token private-value"):
            self.assertNotIn("private-value", json.dumps(operations.error(ValueError(text))))
        from deliver_engine import cli
        import io
        for flags in ([], ["--compact"]):
            output = io.StringIO()
            exc = subprocess.CalledProcessError(1, ["program", "--token", "private-value"])
            with patch.object(sys, "argv", ["engine", *flags, "doctor"]), patch.object(sys, "stderr", output), \
                    patch("deliver_engine.diagnostics.doctor", side_effect=exc):
                self.assertEqual(cli.main(), 1)
            self.assertEqual(json.loads(output.getvalue()), operations.error(exc))
