"""Major review must merge exactly the verified documents, without subprocesses."""
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from harness import Sandbox
from deliver_engine import checks, workspace


class MergeReview(Sandbox):
    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        (workspace.DATA / "reports").mkdir(parents=True)
        self.state = dict(step="review", config={}, flow_id="flow", revision=3, snapshot="a"*64,
                          diff_base="b"*40, spec_hash="c"*64, **{"class": "major"})
        self.paths = checks.reports(self.state)
        for role, name in self.paths.items():
            report = dict(self.state, reviewer=role, verdict="NO_OBJECTIONS", issues=[],
                          positive_notes=["same", role], deviations=[role])
            Path(name).write_text(json.dumps(report))
        self.output = workspace.DATA / "reports/merged-3.json"

    def test_merge_uses_verified_inputs_once(self):
        from deliver_engine import review_schema
        read = review_schema.read_report

        def replace_after_read(path):
            doc = read(path)
            path.write_text("{}")
            return doc

        with patch.object(review_schema, "read_report", side_effect=replace_after_read) as load, \
                patch("subprocess.run", side_effect=AssertionError("unexpected external merge")):
            proof = checks.review(self.state)
        self.assertEqual(load.call_count, 2)
        report = json.loads(self.output.read_text())
        self.assertEqual(report["merged_from"], list(self.paths))
        self.assertEqual(report["positive_notes"], ["same", *self.paths])
        self.assertEqual(proof["reports_hash"], workspace.digest([report]))
        self.assertEqual(proof["deviations"], list(self.paths))
        self.assertEqual(proof["verdict"], "NO_OBJECTIONS")

    def test_stale_report_preserves_output(self):
        self.output.write_text("sentinel")
        path = Path(list(self.paths.values())[-1])
        doc = json.loads(path.read_text())
        path.write_text(json.dumps(dict(doc, revision=2)))
        with self.assertRaisesRegex(ValueError, "stale_report"):
            checks.review(self.state)
        self.assertEqual(self.output.read_text(), "sentinel")

    def test_cli_valid_reports_need_no_external_validator(self):
        programs = self.root / "programs"
        programs.mkdir()
        (programs / "python3").symlink_to(sys.executable)
        command = workspace.ROOT / "bin/merge-review-reports.sh"
        result = subprocess.run(["/bin/bash", command, self.output, *self.paths.values()],
                                env=dict(os.environ, PATH=str(programs)), capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.output.read_text())["merged_from"], list(self.paths))

    def test_failed_merge_write_preserves_previous_artifact(self):
        self.output.write_text("sentinel")
        with patch.object(os, "replace", side_effect=OSError("interruption")), self.assertRaises(OSError):
            checks.review(self.state)
        self.assertEqual(self.output.read_text(), "sentinel")
        self.assertFalse(list(self.output.parent.glob(".deliver-*")))
