"""Recheck the published counts without access to the private session archives."""
import json
from types import SimpleNamespace
import unittest

from replay import detected, HERE, MODES, MUTATIONS


def read(name):
    return json.loads((HERE/name).read_text())


class Stages(unittest.TestCase):
    def test_outcome(self):
        for rc, text in [(1, "ERROR: import"), (1, "FAIL: a\nERROR: b\nFAILED (failures=1)"),
                         (0, "Ran 0 tests\nOK"), (2, "FAIL: a")]:
            with self.assertRaises(ValueError):
                detected(SimpleNamespace(returncode=rc, stderr=text))

    def test_series(self):
        rows = read("costs.json")
        self.assertEqual(len(rows), 13)
        self.assertEqual(sum(r["responses"] for r in rows.values()), 360)
        self.assertEqual(sum(r["tokens"] for r in rows.values()), 8652397)
        self.assertEqual([k for k, r in rows.items() if not r["passed"]], ["02-full"])
        for mode, tokens, ms in [("plain",229334,83951), ("light",2072099,401310),
                                 ("full",3747353,642282)]:
            group = [rows[k+"-"+mode] for k in MUTATIONS]
            self.assertEqual(sum(r["tokens"] for r in group), tokens)
            self.assertEqual(sum(r["cli_ms"] for r in group), ms)
            if mode == "full":
                self.assertEqual(sum(r["spec_turn"]["leader"] for r in group), 686074)
                self.assertEqual(sum(r["spec_turn"]["ms"] for r in group), 155078)
                for role, cost, duration in [("tester",299041,95873), ("implementer",232113,56074)]:
                    self.assertEqual(sum(r["children"][role]["tokens"] for r in group), cost)
                    self.assertEqual(sum(r["children"][role]["ms"] for r in group), duration)

    def test_sensitivity(self):
        data = read("replay.json")
        self.assertEqual(len(data), 18)
        for mode, count in zip((*MODES,"light-target","full-target"), (2,6,6,10,6,7)):
            hits = 0
            for case, entries in MUTATIONS.items():
                findings = data[case+"-"+mode]
                self.assertEqual("original_bug" in findings, mode != "base")
                self.assertEqual("release" in findings, case == "13" and mode == "full")
                hits += len(set(findings) & {name for name, _, _ in entries})
            self.assertEqual(hits, count)

    def test_timings(self):
        times = read("timings.json")
        expected = {(case, mode, variant, scope) for case, entries in MUTATIONS.items()
                    for mode in MODES for variant in ["control", "release", "original_bug",
                                                       *(e[0] for e in entries)]
                    for scope in (["all","target"] if mode in ("full","light") else ["all"])}
        self.assertEqual(len(times), len(expected))
        self.assertEqual({(r["case"],r["mode"],r["variant"],r["scope"]) for r in times}, expected)
        self.assertTrue(all(r["ms"] > 0 for r in times))
