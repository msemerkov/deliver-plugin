"""Cross-platform #107 report checks, using archived observations only."""
import contextlib
import io
from pathlib import Path
import unittest

import compare107
import report107

ROOT = Path(__file__).parent


class Comparison(unittest.TestCase):
    def setUp(self):
        self.mac = report107.load(ROOT/"macos107/arm64.jsonl")
        self.linux = report107.load(ROOT/"linux107/arm64.jsonl")

    def test_tables(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            report107.report(self.mac)
            report107.resume_table(report107.load(ROOT/"macos107/resume.jsonl"), self.mac[0])
        self.assertEqual(out.getvalue(), (ROOT/"tables-macos107.md").read_text())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            compare107.comparison()
        self.assertEqual(out.getvalue(), (ROOT/"comparison107.md").read_text())

    def test_no_platform_substitution(self):
        with self.assertRaisesRegex(ValueError, "wrong platform"):
            compare107.compare(self.linux, self.mac)
        self.mac[1]["hashes"] = self.linux[0]["hashes"]
        with self.assertRaisesRegex(ValueError, "wrong target or build"):
            compare107.compare(self.mac, self.linux)

    def test_consistent_local_but_foreign_snapshot(self):
        for doc in self.mac:
            if doc["size"] == 10000 and doc["edit"]:
                for row in doc["rows"]:
                    row["reply"] = "0"*64
        with self.assertRaisesRegex(ValueError, "platform snapshot mismatch"):
            compare107.compare(self.mac, self.linux)


class Thresholds(unittest.TestCase):
    def test_thresholds(self):
        m = {"python": {"ms": (100, 100)}, "portable": {"ms": (80, 105)},
             "control": {"ms": (100, 100)}}
        self.assertEqual(compare107.verdict(m, "portable"), "в пределах")
        m["portable"]["ms"] = (80, 105.01)
        self.assertEqual(compare107.verdict(m, "portable"), "выше")
        m["control"]["ms"] = (95, 100)
        self.assertEqual(compare107.verdict(m, "portable"), "шум")
        self.assertEqual(compare107.verdict(m, "rust"), "—")
