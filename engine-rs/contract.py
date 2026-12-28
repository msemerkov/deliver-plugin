"""Run after cargo build. Python is only a test oracle."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RUST = HERE / "target/debug/deliver-engine"
sys.path.insert(0, str(ROOT / "tests/engine"))
os.environ.pop("DELIVER_TEST_CLI", None)
import test_cli_contract as contract


class Port(contract.ChatFixture):
    invoke = contract.CliContract.invoke
    start = contract.CliContract.start
    inventory = contract.CliContract.inventory

    def setUp(self):
        super().setUp()
        self.home = self.data / "home"
        self.home.mkdir()
        (self.home / "git").symlink_to(shutil.which("git"))

    def compare(self, *args, mode="", error=None):
        before = self.inventory()
        for cli in (ROOT / "bin/deliver-engine", RUST):
            env = dict(os.environ, HOME=str(self.home), DELIVER_ENGINE=mode)
            if cli == RUST:
                env["PATH"] = str(self.home)
            p = subprocess.run([cli, *args], env=env, cwd=self.wt, text=True,
                               capture_output=True, timeout=15)
            self.assertEqual(p.returncode, int(bool(error)), (args, p))
            self.assertEqual(p.stdout if error else p.stderr, "")
            value = json.loads(p.stderr if error else p.stdout)
            if error:
                self.assertEqual(value, dict(accepted=False, reason=error))
            if cli == RUST:
                self.assertEqual(value, expected)
            else:
                expected = value
            self.assertEqual(before, self.inventory())
        return expected

    def test_instructions(self):
        from deliver_engine import instructions
        self.assertEqual(json.loads((HERE / "src/steps.json").read_text()),
                         json.loads(json.dumps(instructions.STEPS)))

    def test_steps(self):
        for route in ("spec", "light", "prototype-first", "contract-first"):
            for order in ([], ["code-first"], ["tests-first"]):
                self.compare("steps", route, *order)
        self.compare("--shadow", "steps", "light", "--compact")
        self.compare("--compact", "steps", "spec")
        self.compare("--shadow", "--compact", "steps", "contract-first")
        self.compare("steps", "bad", error="invalid_route")
        self.compare("steps", "light", "wrong", error="invalid_order")

    def test_mode(self):
        pref = self.home / ".config/deliver/engine-mode.json"
        def check(*args, expected=None, override="legacy"):
            env = dict(os.environ, HOME=str(self.home), PATH=str(self.home), DELIVER_ENGINE=override)
            proc = subprocess.run([RUST, *args], env=env, cwd=self.wt,
                                  capture_output=True, timeout=10)
            if expected:
                self.assertEqual(proc.returncode, 1, proc)
                self.assertEqual(json.loads(proc.stderr)["reason"], expected)
            else:
                self.assertEqual(proc.returncode, 0, proc)
                self.assertEqual(json.loads(proc.stdout), {"mode": "enforce"})

        check("mode", override="")
        check("set-default", "legacy", expected="unsupported_command")
        self.assertFalse(pref.exists())
        pref.parent.mkdir(parents=True)
        for data in ('{"mode":"legacy"}', 'not json'):
            pref.write_text(data)
            check("--compact", "mode")
            check("set-default", "enforce", expected="unsupported_command")
            self.assertEqual(pref.read_text(), data)
        self.start()
        check("mode")
        state = self.wt / ".agents/deliver/state.json"
        for data, reason in [('{"version":2}', "state_checksum_mismatch"),
                             ('{"version":1}', "unsupported_state_use_migrate_for_v1")]:
            state.write_text(data)
            check("mode", expected=reason)
            self.assertEqual(state.read_text(), data)


if __name__ == "__main__":
    unittest.main()
