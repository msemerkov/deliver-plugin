"""Small regressions for the pooled experiment report."""
import json
import unittest

from results96 import HERE, aggregate


class Results(unittest.TestCase):
    def setUp(self):
        self.data = {n: json.loads((HERE/f"block{n}_results.json").read_text()) for n in ("13","17")}
        # Synthetic third row for testing the calculation before the final trial.
        from copy import deepcopy
        third = deepcopy(self.data["17"])
        for v in "ABCD":
            third["variants"][v]["checks"]["hits"] = ["raw_duration"]
        self.data["14"] = third

    def test_denominators_and_review_only(self):
        report = aggregate(self.data)
        self.assertEqual(report["variants"]["B"]["primary_scored"],7)
        self.assertEqual(report["variants"]["A"]["primary_scored"],10)
        self.assertEqual(report["variants"]["E"]["control"][0],58598+2*57242)
        self.assertEqual(report["totals"]["tokens"],765979+2*658787)

    def test_partial_and_corrupt(self):
        with self.assertRaises(ValueError):
            aggregate({"13":self.data["13"]})
        self.data["14"]["variants"]["A"]["checks"]["hits"] *= 2
        with self.assertRaises(ValueError):
            aggregate(self.data)
