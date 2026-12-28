"""Differential replay. Only Python prepares states and runs transitions."""
import json
import os
from pathlib import Path
import subprocess
import shutil
import tempfile
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from release_fixture import codex_hooks
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "tests/engine"))
os.environ.pop("DELIVER_TEST_CLI", None)
import test_budget
import test_guidance
import test_chat
import test_evidence
import test_cli_contract


class Compare:
    inventory = test_cli_contract.CliContract.inventory
    maxDiff = None

    def check_next(self, args, expected):
        before = self.inventory()
        with tempfile.TemporaryDirectory() as tools:
            (Path(tools) / "git").symlink_to(shutil.which("git"))
            result = subprocess.run([HERE / "target/debug/deliver-engine", *args],
                                    cwd=self.wt, env=dict(os.environ, PATH=tools),
                                    capture_output=True, text=True, timeout=30)
        self.assertEqual(self.inventory(), before)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        actual = json.loads(result.stdout)
        if "task_budget" in expected:
            # Sequential calls can straddle a second. Never normalize the decision.
            a, b = actual["task_budget"]["used"], expected["task_budget"]["used"]
            self.assertIn(a["seconds"] - b["seconds"], (0, 1))
            a["seconds"] = b["seconds"]
        self.assertEqual(actual, expected)

    def cmd(self, *args, **kwargs):
        reply = super().cmd(*args, **kwargs)
        if "next" in args and not kwargs.get("error"):
            self.check_next(args, reply)
        return reply


class Guidance(Compare, test_guidance.Guidance):
    def test_compact_redacts_pending_intent(self):
        from deliver_engine import store
        self.start()
        state = store.load(store.STATE)
        state.update(step="ci", pushed_sha="a"*40, mr_id="12", ci_status="running",
                     publication={"intent": {"message": "token=private-value"}})
        state["journal"][-1]["next_step"] = "ci"
        store.append(state, "poll", "req", "sync_ci", "ci", "engine")
        state["journal"][-1]["evidence"] = {"missing_checks": ["unit"]}
        store.persist(state)
        self.assertEqual(self.cmd("next", "--compact")["pending_write"]["message"], "[redacted]")


class Budget(Compare, test_budget.Budget):
    def test_usage_regression(self):
        state = self.init(tokens=100, cost_usd=1)
        self.usage(state)
        self.cmd("resume")
        self.assertFalse(self.cmd("next")["task_budget"]["paused"])
        (self.root / "root-worker").write_text("")
        budget = self.cmd("--compact", "next")["task_budget"]
        self.assertEqual(budget["usage_issue"], "usage_regression")
        self.assertEqual(budget["used"]["tokens"], 30)
        self.assertTrue(budget["paused"])


class Evidence(Compare, test_evidence.Evidence):
    def test_artifacts(self):
        self.gate()
        self.cmd("next")
        s = json.loads(self.state.read_text())
        (self.wt / s["last_checks"]["test"]["log"]).write_text("tampered")
        self.assertNotIn("approve", self.cmd("next", "--compact")["expected"])


class Chat(Compare, test_chat.ChatFixture):
    def test_gate(self):
        self.gate()
        for args in [("next",), ("--compact", "next")]:
            self.check_next(args, self.run_cli(*args))

    def test_optional_order_and_required_artifact(self):
        self.gate(local_checks=[dict(id=name, argv=["false"], required=False)
                                for name in ("lint", "audit")])
        expected = self.run_cli("next", "--compact")
        self.assertEqual(expected["optional_failures"], ["lint", "audit"])
        self.assertIn("approve", expected["expected"])
        self.check_next(("next", "--compact"), expected)

    def test_interactive_gate(self):
        self.gate(main_checkout="interactive")
        (self.main / "product").write_text("private change")
        expected = self.run_cli("next")
        self.assertEqual(expected["expected"], ["abort"])
        self.assertNotIn("chat_binding", expected)
        self.check_next(("next",), expected)

    def test_policy_and_workflows(self):
        (self.wt / ".github/workflows").mkdir(parents=True)
        (self.wt / ".github/workflows/test.yml").write_text(
            "steps:\n  - run: |\n      cargo test --locked\n      echo $SECRET\n")
        (self.wt / ".gitlab-ci.yml").write_text("test:\n  script:\n    - pytest -q\n")
        (self.wt / ".github/deliver.json").write_text(json.dumps(
            dict(label_rules={"patch": ["product"]}, required_checks=["base-test"])))
        self.git("add", ".github", ".gitlab-ci.yml")
        self.git("commit", "-m", "policy")
        self.diff_base = "HEAD"
        self.gate(auto_publish=True, auto_labels=True, message="test", required_checks=["extra"])
        expected = self.run_cli("next")
        self.assertEqual(expected["analysis"]["ci_commands"], ["cargo test --locked", "pytest -q"])
        self.assertEqual(expected["analysis"]["label_matches"], {"patch": ["product"]})
        self.check_next(("next",), expected)

    def test_codex_registration(self):
        from deliver_engine import decisions
        self.host = "codex"
        os.environ["CODEX_THREAD_ID"] = self.sid
        self.gate()
        self.check_next(("next",), self.run_cli("next"))
        path = self.root / ".codex/hooks.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(codex_hooks(decisions.codex_command())))
        expected = self.run_cli("next")
        self.assertIn("chat_binding", expected)
        path.write_text(json.dumps(codex_hooks(decisions.codex_command(), HERE / "target/debug/deliver-engine")))
        self.check_next(("next",), expected)

    def test_auto_plan(self):
        self.git("remote", "set-url", "origin", "https://example.invalid/team/project.git")
        self.gate(auto_publish=True, message="test")
        self.check_next(("next",), self.run_cli("next"))
        self.git("remote", "set-url", "origin", "https://example.invalid/team/other.git")
        self.check_next(("next",), self.run_cli("next"))


if __name__ == "__main__":
    unittest.main()
