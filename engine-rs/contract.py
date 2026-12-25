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
        self.compare("mode")
        p = self.home / ".config/deliver/engine-mode.json"
        p.parent.mkdir(parents=True)
        p.write_text('{"mode":"enforce"}')
        self.compare("--compact", "mode")
        self.compare("mode", mode="legacy")
        p.write_text('{"mode":"invalid"}')
        self.compare("mode", error="invalid_engine_mode")
        p.write_text('{"mode":"enforce"}')
        self.compare("mode", mode="bad", error="invalid_engine_mode")
        self.start()
        self.compare("--shadow", "mode", mode="legacy")
        state = self.wt / ".agents/deliver/state.json"
        state.write_text('{"version":2}')
        self.compare("mode", error="state_checksum_mismatch")
        state.write_text('{"version":1}')
        self.compare("mode", mode="enforce")
        self.assertEqual(p.read_text(), '{"mode":"enforce"}')


if __name__ == "__main__":
    unittest.main()
