from dataclasses import replace
import json
import unittest

import score97 as score


class Scores(unittest.TestCase):
    def setUp(self):
        self.rows = [score.Attempt(pair, arm, "gate_b", True, 100, cli_ms=60, elapsed_ms=120,
                                   operator_ms=30, cost_micros=10, interventions=0, incidents=0,
                                   defects=0, missed=0, findings=0, false_findings=0)
                     for pair, arm in score.ORDER]

    def test_control_is_never_external_or_billed(self):
        report = score.rehearsal()
        self.assertTrue(report["offline"])
        self.assertIsNone(report["delivery_cost"])
        self.assertIsNone(report["external_ci_successes"])
        self.assertEqual(report["arms"]["light"]["simulated_ci"], 2)
        for arm, tokens in (("light", 720), ("full", 900)):
            metrics = report["arms"][arm]
            self.assertEqual(metrics["solved"], 2)
            self.assertEqual(metrics["tokens"]["total"], tokens)
            self.assertIsNone(metrics["cost_per_solution"])
            self.assertIsNone(metrics["active_ms"]["p95"])
            self.assertIsNone(metrics["incidents"])
            for pair in ("01", "02"):
                self.assertEqual(report["pairs"][pair][arm]["tokens"], tokens // 2)
        for field in ("head", "files", "roles", "base", "engine", "job", "run"):
            self.assertNotIn(f'"{field}"', json.dumps(report))

    def test_failed_attempt_included_and_shared_cost_split_once(self):
        self.rows[-1] = replace(self.rows[-1], state="failed", tokens=250, elapsed_ms=240,
                                interventions=2, incidents=1, missed=1, defects=3)
        report = score.summarize(self.rows, {"01": 5, "02": 10})
        light = report["arms"]["light"]
        self.assertEqual(light["cost_per_solution"], 27.5)
        self.assertEqual(report["arms"]["full"]["cost_per_solution"], 13.75)
        self.assertEqual(light["tokens"]["total"], 350)
        self.assertEqual(light["active_ms"], {"total": 300, "p50": 90, "p95": 210})
        self.assertEqual(light["interventions"], 2)
        self.assertEqual(light["incidents"], 1)
        self.assertEqual(light["missed_rate"], 1 / 3)
        self.assertIsNone(light["false_rate"])
        self.assertTrue(report["pairs"]["02"]["discordant"])

    def test_missing_is_unknown(self):
        for state in ("gate_b", "stalled", "open"):
            self.rows[0] = replace(self.rows[0], state=state, accepted=None, cli_ms=None)
            report = score.summarize(self.rows, {"02": 0})
            light = report["arms"]["light"]
            self.assertIsNone(light["solved"])
            self.assertIsNone(light["cost_micros"]["total"])
            self.assertIsNone(light["cli_ms"]["p95"])
            self.assertIsNone(report["pairs"]["01"]["discordant"])
            self.assertEqual(light["states"][state], 1 + (state == "gate_b"))

    def test_cancelled_unpaired(self):
        report = score.summarize([replace(self.rows[0], state="cancelled")], {"01": 0})
        self.assertIsNone(report["arms"]["light"]["cost_per_solution"])
        self.assertEqual(report["arms"]["light"]["solved"], 0)
        self.assertIsNone(report["pairs"]["01"]["discordant"])
        self.assertEqual(report["arms"]["full"]["attempts"], 0)

    def test_denominators(self):
        self.rows[0] = replace(self.rows[0], findings=1, false_findings=1)
        self.rows[-1] = replace(self.rows[-1], findings=9, false_findings=1)
        self.assertEqual(score.summarize(self.rows, {})["arms"]["light"]["false_rate"], 0.2)

    def test_invalid_measurements(self):
        for bad in (dict(tokens=True), dict(cost_micros=-1), dict(cli_ms=2.5), dict(state="secret"),
                    dict(operator_ms=121), dict(missed=1), dict(false_findings=2),
                    dict(accepted=1), dict(simulated_ci=True), dict(ci_ms=0)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                replace(self.rows[1], **bad)

    def test_reject_duplicate_and_unmatched(self):
        for rows in (self.rows[1:], self.rows * 2, self.rows[::-1]):
            with self.assertRaises(ValueError):
                score.summarize(rows, {})
        for costs in ({"01": False}, {"03": 1}):
            with self.assertRaises(ValueError):
                score.summarize(self.rows, costs)

    def test_offline_timing_cannot_overwrite_measurements(self):
        times = dict.fromkeys(score.ORDER, (100, 5))
        for rows, bad in ((self.rows, times), (score.control_rows(), {}),
                          (score.control_rows(), dict.fromkeys(score.ORDER, (False, 1)))):
            with self.assertRaises(ValueError):
                score.with_times(rows, bad)

    def test_offline_gate_b_timer(self):
        import timing97
        waits = dict(intake=1, tests=2, implementation=3, gate_b=999993)
        row = dict(key="01-light", start=0, last=2_999_998, closed=True, waits=waits,
                   boot="a"*64, revision=6, limit=timing97.LIMIT_NS)
        self.assertEqual(timing97.completed(row, "01-light"), (1, 0))
        for edit in (dict(closed=1), dict(closed=False), dict(key="02-light"),
                     dict(waits=dict(waits, gate_a=0)), dict(waits=dict(waits, intake=True)),
                     dict(waits=dict(waits, tests=-1)), dict(revision=5), dict(start=-1),
                     dict(last=999999), dict(last=timing97.LIMIT_NS+999999),
                     dict(last=1.5), dict(limit=1800), dict(boot="")):
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                timing97.completed(dict(row, **edit), "01-light")
