"""The engine and the portable reviewer validator must agree."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from deliver_engine import review_schema
from deliver_engine.workspace import ROOT


class ReviewSchema(unittest.TestCase):
    def test_portable_parity(self):
        issue = dict(id="1", severity="MAJOR", owner="tester", location="file", rule="r",
                     summary="problem", fix="fix", source="reviewer")
        good = dict(verdict="OBJECTIONS", issues=[issue])
        clean = dict(verdict="NO_OBJECTIONS", issues=[])
        reviewer = "deliver-correctness-reviewer"
        cases = [None, [], {}, good, clean, dict(clean, verdict="OBJECTIONS"),
                 dict(good, verdict="NO_OBJECTIONS"), dict(clean, issues=None),
                 dict(clean, issues=[False]), dict(good, reviewer=reviewer),
                 dict(good, reviewer=reviewer, issues=[dict(issue, confidence="CONFIRMED")])]
        for field in ("reviewer", "mode", "diff_base", "created_at"):
            cases += [dict(clean, **{field: val}) for val in (None, "", 42)]
        for field in ("positive_notes", "merged_from"):
            cases += [dict(clean, **{field: val}) for val in (None, ["ok"], [None], "bad")]
        for field in issue:
            cases.append(dict(good, issues=[{k: v for k, v in issue.items() if k != field}]))
            cases.extend(dict(good, issues=[dict(issue, **{field: val})]) for val in ("", 1))
        for extra in (dict(sources=[]), dict(sources=[""]), dict(sources=["a"]), dict(sources=None),
                      dict(source=reviewer), dict(confidence=None), dict(confidence="PLAUSIBLE"),
                      dict(severity="BLOCKER", confidence="PLAUSIBLE"), dict(severity="MINOR"),
                      dict(severity="MINOR", confidence="PLAUSIBLE", source=reviewer)):
            cases.extend(dict(doc, issues=[dict(issue, **extra)]) for doc in (clean, good))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"report.json"
            for value in cases:
                with self.subTest(value=value):
                    path.write_text(json.dumps(value))
                    rc = subprocess.run([ROOT/"bin/validate-review-json.sh", path], capture_output=True).returncode
                    self.assertIn(rc, (0, 1))
                    self.assertEqual(review_schema.valid_report(value), rc == 0)

    def test_bad_json_is_not_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"report.json"
            for extra in ('NaN', 'Infinity', '"\\ud800"', '1}{}'):
                path.write_text('{"verdict":"NO_OBJECTIONS","issues":[],"extra":' + extra + '}')
                with self.assertRaisesRegex(ValueError, "missing_or_invalid_report"):
                    review_schema.read_report(path)
