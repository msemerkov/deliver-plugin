"""Public baseline tests, shared by both light and full."""
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from deliver_engine import metrics, token_audit


class Reports(unittest.TestCase):
    def test_partial_cache(self):
        row = token_audit.counts(dict(input_tokens=8, cached_input_tokens=5, output_tokens=3))
        self.assertEqual((row["uncached_input_tokens"], row["total_tokens"]), (3, 11))

    def test_invalid(self):
        for value in (True, -1, 2.0):
            with self.assertRaises(ValueError):
                metrics.validate_labels(dict(tokens=value))

    def test_annotations(self):
        metrics.validate_labels(dict(tokens=2, cost_usd=0.1, missed=1, defects=2))
        with self.assertRaises(ValueError):
            metrics.validate_labels(dict(missed=2, defects=1))


if __name__ == "__main__":
    unittest.main()
