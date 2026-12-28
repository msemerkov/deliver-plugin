"""Pair a migrated single-assert project on Python 2.8 and the Rust release."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import checks_contract
from context_contract import Sandbox
from release_fixture import project


class Project(Sandbox):
    start = checks_contract.Pair.start
    pair = checks_contract.Pair.pair
    maxDiff = None

    def test_migrated_project(self):
        self.start(**project())
        path = Path("test.py")
        for source in (
            'raise RuntimeError("broken")',
            'assert False, "wrong marker"',
            'assert True, "broken"',
            'raise SystemExit(1)\nassert False, "broken"',
        ):
            path.write_text(source)
            self.pair("red", "expected_failure_missing")
        path.write_text('from pathlib import Path\nassert Path("product").read_text()=="fixed", "broken"')
        self.assertEqual(self.pair("red")["step"], "implement")
        Path("product").write_text("fixed")
        self.pair("implement")
        self.assertEqual(self.pair("green")["step"], "review")


if __name__ == "__main__":
    unittest.main()
