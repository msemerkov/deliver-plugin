"""Public intake command, including an independent table of expected recommendations."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class Advice(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.profile = self.root / ".deliver.yaml"

    def run_cli(self, *args):
        return subprocess.run([ROOT/"bin/deliver-engine", "recommend-route", *args],
                              cwd=self.root, capture_output=True, text=True, timeout=10)

    def advise(self, paths, lines, current="patch/light", risk="none",
               coverage="adequate", requirements="clear"):
        klass, route = current.split("/")
        result = self.run_cli("--route", route, "--class", klass, "--risk", risk,
                              "--lines", str(lines), "--coverage", coverage,
                              "--requirements", requirements, "--paths", *paths)
        self.assertEqual(result.returncode, 0, result.stderr)
        view = json.loads(result.stdout)
        self.assertEqual(view["current"], current)
        self.assertTrue(view["advisory_only"])
        return view

    def test_holdout(self):
        self.profile.write_text('sensitive_paths:\n  - "lib/tenant/**"\n  - docs/policy.md\n')
        cases = json.loads((ROOT/"evals/reliability/route95/cases.json").read_text())
        for row in cases:
            with self.subTest(case=row.pop("case")):
                expected, reason = row.pop("expect"), row.pop("reason")
                view = self.advise(**row)
                self.assertEqual(view["recommended"], expected)
                self.assertIn(reason, view["reasons"])
        self.assertEqual(list(self.root.iterdir()), [self.profile])

    def test_unknowns_and_invalid_scope(self):
        v = json.loads(self.run_cli("--route","light","--class","patch").stdout)
        self.assertEqual(v["recommended"], "patch/light")
        self.assertIn("unknown_paths", v["reasons"])
        self.assertTrue(v["insufficient_data"])
        for path in ("../escape", "/abs", "a/../b", "./docs/a.md", "x\\y"):
            with self.subTest(path=path):
                self.assertEqual(self.run_cli("--route","light","--class","patch",
                                              "--paths",path).returncode, 1)
        self.assertEqual(self.run_cli("--route","light","--class","major").returncode, 1)

    def test_profile_is_data_only(self):
        self.profile.write_text(json.dumps({"sensitive_paths":["special"],"build":["touch","bad"]}))
        self.assertIn("sensitive_path",self.advise(["special/x"],1)["reasons"])
        self.assertNotIn("sensitive_path",self.advise(["specialty/x"],1)["reasons"])
        self.assertFalse((self.root/"bad").exists())
        self.profile.unlink()
        self.profile.symlink_to(self.root/"missing")
        self.assertTrue(self.advise(["special/x"],1)["insufficient_data"])
        self.profile.unlink()
        for bad in ("sensitive_paths: x", "sensitive_paths:\n - ../other",
                    '{"sensitive_paths":[],"sensitive_paths":["x"]}'):
            self.profile.write_text(bad)
            self.assertIn("unknown_profile",self.advise(["x"],1)["reasons"])

    def test_edges(self):
        self.assertEqual(self.advise(["x"],299)["recommended"], "patch/light")
        self.assertEqual(self.advise(["x"],300)["recommended"], "minor/spec")
        self.assertEqual(self.advise([str(i) for i in range(10)],1)["recommended"], "minor/spec")
        self.assertEqual(self.advise(["auth.py"],1,coverage="unknown")["recommended"], "patch/light")
        self.assertEqual(self.advise(["x"],1,current="major/spec",coverage="weak")["recommended"],"major/spec")

    def test_conflict_and_docs(self):
        view = self.advise(["sdk/x"], 1, risk="new-boundary", requirements="exploratory")
        self.assertEqual(view["recommended"], "patch/light")
        self.assertIn("resolve_route_conflict", view["reasons"])
        self.assertTrue(view["insufficient_data"])
        self.assertEqual(self.advise(["docs/api.md"], 500)["recommended"], "patch/light")
        self.assertEqual(self.advise(["docs/api.md"], 500, risk="auth")["recommended"], "minor/spec")
