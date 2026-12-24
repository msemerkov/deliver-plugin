"""Repository settings, explicit operator consent and immutable intake."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from harness import Sandbox
from deliver_engine import cli, store
from deliver_engine.workspace import DATA, ROOT, digest

BIN = ROOT / "bin/deliver-engine"
PROFILE = """route: light
base: main
forge: github
sensitive_paths:
  - "lib/tenant/**"
required_checks: ["project", "shared"]
local_checks:
  - id: build
    argv: ["true"]
    required: true
  - id: test
    argv: ["true"]
    required: true
  - id: lint
    argv: ["false"]
    required: false
"""


class Profile(Sandbox):
    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        self.file = Path(".deliver.yaml")
        self.file.write_text(PROFILE)
        self.git("add", ".deliver.yaml")
        self.git("commit", "-m", "profile")
        DATA.mkdir(parents=True)
        (DATA / "plan.md").write_text("approved")
        self.config = DATA / "config.json"
        self.task = dict(product=["product"], tests=["test.py"], required_checks=["task", "shared"])
        self.config.write_text(json.dumps(self.task))

    def cmd(self, action, *extra, error=None):
        p = subprocess.run([BIN, action, "--config", self.config, *extra],
                           capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(p.returncode, int(bool(error)), (p.stdout, p.stderr))
        if error:
            self.assertIn(error, p.stderr)
            self.assertEqual(p.stdout, "")
        else:
            return json.loads(p.stdout)

    def approve(self, *extra, wrong=False):
        output, prompt = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", [str(BIN), "profile", "--config", str(self.config), "--approve", *extra]), \
                patch.object(sys, "stdin") as terminal, patch.object(sys, "stdout", output), \
                patch.object(sys, "stderr", prompt), patch.object(prompt, "isatty", return_value=True), \
                patch("builtins.input", side_effect=lambda: "no" if wrong else prompt.getvalue().splitlines()[-1]):
            terminal.isatty.return_value = True
            self.assertEqual(cli.main(), int(wrong), prompt.getvalue())
        self.assertIn('"argv"', prompt.getvalue())
        if not wrong:
            self.assertEqual(json.loads(output.getvalue())["approval"], "approved")

    def test_preview_precedence_and_required_union(self):
        self.config.write_text(json.dumps(dict(self.task, test=["task-test"])))
        with patch("deliver_engine.diagnostics.base_requirements", return_value=["policy", "shared"]):
            from deliver_engine import intake
            plan = intake.preview(intake.Start(config=str(self.config), forge="gitlab"))
        self.assertEqual(plan["required_checks"], ["policy", "project", "shared", "task"])
        self.assertEqual(plan["sources"]["required_checks"]["shared"], ["profile", "task", "base"])
        self.assertEqual(plan["forge"], "gitlab")
        self.assertEqual(plan["sources"]["forge"], "task")
        self.assertEqual(plan["sources"]["route"], "profile")
        self.assertEqual(plan["sources"]["local_checks"], {"build":"profile", "test":"task", "lint":"profile"})
        self.assertEqual(plan["local_checks"][1]["argv"], ["task-test"])
        self.assertFalse(store.STATE.exists())
        self.assertFalse((DATA / "engine.lock").exists())
        advice = subprocess.check_output([BIN, "recommend-route", "--class", "patch", "--route", "light",
                                          "--paths", "lib/tenant/a"])
        self.assertIn("sensitive_path", json.loads(advice)["reasons"])

    def test_approval_binding_and_active_flow(self):
        self.assertEqual(self.cmd("profile")["approval"], "required")
        self.cmd("init", error="profile_approval_required")
        self.cmd("profile", "--approve", error="operator_terminal_required")
        self.approve(wrong=True)
        self.cmd("init", error="profile_approval_required")
        self.assertFalse(store.STATE.exists())
        self.approve()
        self.assertEqual(self.cmd("profile")["approval"], "approved")
        self.config.write_text(json.dumps(dict(self.task, test=["different"])))
        self.cmd("init", error="profile_approval_required")
        self.config.write_text(json.dumps(self.task))
        self.file.write_text(PROFILE.replace("required: false", "required: true"))
        self.cmd("init", error="profile_approval_required")
        self.file.write_text(PROFILE)
        start = self.cmd("init")
        self.file.write_text(PROFILE.replace('["true"]', '["touch", "unapproved"]'))
        self.assertEqual(self.cmd("profile")["approval"], "required")
        self.assertEqual(json.loads(subprocess.check_output([BIN, "next"]))["local_checks"], start["local_checks"])
        self.assertFalse(Path("unapproved").exists())
        self.file.write_text(PROFILE)
        for kind, path in (("implement", "product"), ("tests", "test.py"), ("green", None)):
            if path:
                Path(path).write_text("pass")
            start = json.loads(subprocess.check_output([BIN, "event", kind, "--id", kind,
                               "--flow", start["flow_id"], "--rev", str(start["revision"])]))
        self.assertEqual(start["step"], "review")
        self.assertEqual(store.load(store.STATE)["config"]["required_checks"], ["project", "shared", "task"])

    def test_reject_invalid_profile(self):
        for bad in ("route: light\nroute: spec", "base: !!python/object:bad", "auto_publish: true",
                    "local_checks: [1]", "local_checks: &commands", "sensitive_paths: [\"../outside\"]",
                    "required_checks: [1]", "test: echo", "base: " + "x" * 65536):
            with self.subTest(bad=bad[:40]):
                self.file.write_text(bad)
                self.cmd("profile", error="invalid_")
        self.file.unlink()
        self.file.symlink_to(self.config)
        self.cmd("profile", error="invalid_profile")

    def test_approval_is_local_to_one_repository(self):
        self.approve()
        sibling = self.root / "sibling"
        self.git("worktree", "add", "-b", "another", str(sibling), "HEAD")
        self.config = self.config.resolve()
        os.chdir(sibling)
        self.assertEqual(self.cmd("profile")["approval"], "approved")
        other = self.root / "other"
        self.git("init", "-b", "main", str(other), cwd=self.root)
        os.chdir(other)
        self.file.write_text(PROFILE)
        self.git("add", ".deliver.yaml", cwd=other)
        self.git("commit", "-m", "same profile", cwd=other)
        self.assertEqual(self.cmd("profile")["approval"], "required")

    def test_drift_blocks_execution_even_when_both_copies_change(self):
        self.approve()
        self.cmd("init")
        state = store.load(store.STATE)
        for plan in (state["local_checks"], state["config"]["local_checks"]):
            plan[0]["argv"] = ["touch", "unapproved"]
        state["step"] = "green"
        state["journal"][-1]["next_step"] = "green"
        store.atomic(store.STATE, dict(state, checksum=digest(state)))
        p = subprocess.run([BIN, "event", "green", "--id", "green", "--flow", state["flow_id"],
                            "--rev", "0"], capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        self.assertIn("unconfirmed_local_checks", p.stderr)
        self.assertFalse(Path("unapproved").exists())

    def test_block_argv_and_task_test(self):
        self.file.write_text("""base: main
route: light
local_checks:
  - id: lint
    argv:
      - ruff
      - check
      - src
    required: true
""")
        self.config.write_text(json.dumps(dict(self.task, test=["true"])))
        plan = self.cmd("profile", "--route", "spec", "--class", "major")
        self.assertEqual(plan["route"], "spec")
        self.assertEqual(plan["sources"]["route"], "task")
        self.assertEqual(plan["local_checks"][0]["argv"], ["ruff", "check", "src"])
        self.assertEqual(plan["local_checks"][1]["id"], "test")

    def test_no_commands_no_approval(self):
        self.file.write_text(json.dumps(dict(route="light", base="main", sensitive_paths=["docs"])))
        self.config.write_text(json.dumps(dict(self.task, test=["true"])))
        self.assertEqual(self.cmd("profile")["approval"], "not_required")
        self.git("commit", "-am", "metadata only")
        self.assertEqual(self.cmd("init")["step"], "implement")

    def test_legacy_sensitive_paths(self):
        for indent in ("", " ", "  ", "    "):
            with self.subTest(indent=indent):
                self.file.write_text(f"sensitive_paths:\n{indent}- lib/tenant/**\n{indent}- docs/policy.md\nroute: light\nbase: main\ntest: [ok]\n")
                self.assertEqual(self.cmd("profile")["sensitive_paths"], ["lib/tenant/**", "docs/policy.md"])
                result = subprocess.check_output([BIN, "recommend-route", "--class", "patch", "--route", "light",
                                                  "--paths", "lib/tenant/a", "--lines", "10", "--risk", "none",
                                                  "--coverage", "adequate", "--requirements", "clear"])
                self.assertEqual(json.loads(result)["recommended"], "minor/spec")

    def test_invalid_sensitive_path(self):
        for path in ("   ", "a\x00b"):
            with self.subTest(path=path):
                self.file.write_text(json.dumps(dict(sensitive_paths=[path])))
                self.cmd("profile", error="invalid_scope_path")
        p = subprocess.run([BIN, "recommend-route", "--class", "patch", "--route", "light", "--paths", "  "],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        self.assertIn("invalid_scope_path", p.stderr)
