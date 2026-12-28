import json
from pathlib import Path
import unittest

import paired107


class Next107(unittest.TestCase):
    def load(self, name="first"):
        return json.loads((Path(__file__).parent / "next107" / (name + ".json")).read_text())

    def test_recorded(self):
        for name in ("first", "repeat"):
            doc = self.load(name)
            self.assertEqual(len(doc["rows"]), 80)
            self.assertEqual(paired107.summarize(doc["rows"]), doc["summary"])
            self.assertEqual(doc["reference"], paired107.REF)

    def test_reject_incomplete_or_unbalanced(self):
        rows = self.load()["rows"]
        with self.assertRaises(ValueError):
            paired107.summarize(rows[:-4])
        rows[4:8] = reversed(rows[4:8])
        with self.assertRaises(ValueError):
            paired107.summarize(rows)

    def test_reject_different_decision_or_bad_measurement(self):
        for field, bad in (("reply", "different"), ("ms", float("nan")), ("rss_mib", 0)):
            rows = self.load()["rows"]
            rows[1][field] = bad
            with self.assertRaises(ValueError):
                paired107.summarize(rows)
