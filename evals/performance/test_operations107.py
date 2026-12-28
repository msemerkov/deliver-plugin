"""Regression checks on the full Linux data set and deliberately broken copies."""
import contextlib
import io
import json
from pathlib import Path
import unittest

import report107


class Operations107(unittest.TestCase):
    def setUp(self):
        self.base = Path(__file__).parent
        raw = (self.base / "linux107" / "arm64.jsonl").read_text()
        self.docs = [json.loads(line) for line in raw.splitlines()]

    def test_tables(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            report107.report(self.docs)
            report107.resume_table(report107.load(self.base/"linux107/resume.jsonl"), self.docs[0])
        self.assertEqual(buf.getvalue(), (self.base / "tables107.md").read_text())

    def test_no_missing_or_unbalanced_pairs(self):
        doc = self.docs[0]
        with self.assertRaisesRegex(ValueError, "incomplete trial"):
            report107.trial(dict(doc, rows=doc["rows"][:-1]))
        doc["rows"][3:6] = reversed(doc["rows"][3:6])
        with self.assertRaisesRegex(ValueError, "bad pairing"):
            report107.trial(doc)

    def test_route_contains_five_steps(self):
        del self.docs[0]["rows"][0]["parts"]["red"]
        with self.assertRaisesRegex(ValueError, "route mismatch"):
            report107.verify(self.docs)

    def test_snapshot_hashes_must_agree(self):
        for d in self.docs:
            if d["operation"] == "checkout" and d["size"] == 100000:
                for r in d["rows"]:
                    r["reply"] = "0"*64
        with self.assertRaisesRegex(ValueError, "methods disagree"):
            report107.verify(self.docs)

    def test_no_mixed_binaries(self):
        self.docs[-1]["hashes"]["rust"] = "0"*64
        with self.assertRaisesRegex(ValueError, "wrong target or build"):
            report107.verify(self.docs)

    def test_repeat_required_when_control_is_noisy(self):
        self.assertTrue(report107.noisy(report107.trial(self.docs[0])))
        with self.assertRaisesRegex(ValueError, "missing repeat"):
            report107.verify([self.docs[0], *self.docs[2:]])

    def test_resume_requires_identical_decisions_within_block(self):
        doc = report107.load(self.base/"linux107/resume.jsonl")[0]
        doc["rows"][3]["reply"] = "foreign"
        with self.assertRaisesRegex(ValueError, "resume mismatch"):
            report107.trial(doc)

    def test_nonpositive_step(self):
        self.docs[0]["rows"][0]["parts"]["init"]["ms"] = -1
        with self.assertRaisesRegex(ValueError, "invalid step measurement"):
            report107.trial(self.docs[0])
