"""Regression tests for the experimental non-engine boundary."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import admission122 as gate


class Admission(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        (self.source / "new.txt").write_text("candidate")
        self.marker = self.root / "launched"
        self.command = ["/bin/sh", "-ec", 'cat > "$1"', "_", str(self.marker)]
        self.validator = Path(__file__).resolve().parents[2] / "bin/validate-review-json.sh"

    def job(self, roles=("deliver-code-reviewer",)):
        return gate.Job(self.root / "private", self.source, roles, 1, self.validator, self.command)

    def review(self, task):
        report = dict(task.fields, verdict="NO_OBJECTIONS", issues=[])
        data = json.dumps(report).encode()
        task.file.write_bytes(data)
        meta = dict(session=task.session, agent="a", role=task.role, active=False,
                    message=task.message, digest=hashlib.sha256(data).hexdigest())
        rows = [dict(subtype="task_started", task_id="a", subagent_type=task.role),
                dict(subtype="hook_started", hook_event="SubagentStop", hook_id="h"),
                dict(subtype="hook_response", hook_event="SubagentStop", hook_id="h",
                     exit_code=0, outcome="success", stdout="", stderr=json.dumps(meta)),
                dict(subtype="task_notification", task_id="a", status="completed", summary=task.message)]
        return [dict(type="system", session_id=task.session, **row) for row in rows] + [
            dict(session_id=task.session, type="result", subtype="success", is_error=False)]

    def test_only_complete_set_and_once(self):
        job = self.job(("deliver-code-reviewer", "deliver-correctness-reviewer"))
        job.run(self.review)
        bundle = json.loads(self.marker.read_text())
        self.assertEqual(len(bundle["reports"]), 2)
        self.assertEqual(bundle["files"]["new.txt"], "Y2FuZGlkYXRl")
        with self.assertRaises(gate.Denied):
            job.run(self.review)

    def test_corruption(self):
        def attack(task):
            rows = self.review(task)
            if change == "swap":
                task.file.write_bytes(task.file.read_bytes()+b" ")
            elif change == "symlink":
                task.file.rename(task.file.with_suffix(".other"))
                task.file.symlink_to(task.file.with_suffix(".other"))
            elif change == "missing":
                task.file.unlink()
            elif change == "snapshot":
                (self.source / "extra").write_text("changed")
            elif change == "skip":
                del rows[1:3]
            elif change == "foreign":
                rows[2]["session_id"] = "alien"
            elif change == "agent":
                rows[3]["task_id"] = "b"
            elif change == "rejection":
                rows[2]["stdout"] = '{"continue":false}'
            elif change == "path":
                rows[3]["summary"] += ".other"
            elif change == "truncated":
                rows.pop()
            else:
                data = json.loads(task.file.read_bytes())
                data[change] = "wrong"
                raw = json.dumps(data).encode()
                if change == "duplicate":
                    raw = b'{"verdict":"OBJECTIONS",' + raw[1:]
                task.file.write_bytes(raw)
                meta = json.loads(rows[2]["stderr"])
                meta["digest"] = hashlib.sha256(raw).hexdigest()
                rows[2]["stderr"] = json.dumps(meta)
            return rows

        for change in ("swap", "symlink", "missing", "snapshot", "skip", "foreign", "agent",
                       "rejection", "path", "truncated", "reviewer", "cycle", "snapshot_sha256",
                       "job_id", "duplicate", "issues"):
            with self.subTest(change=change):
                with self.assertRaises(gate.Denied):
                    self.job().run(attack)
                self.assertFalse(self.marker.exists())

    def test_crash_and_missing_second_role(self):
        job = self.job(("deliver-code-reviewer", "deliver-spec-reviewer"))
        def partial(task):
            if task.fields["reviewer"] == "deliver-spec-reviewer":
                raise TimeoutError()
            return self.review(task)
        with self.assertRaises(TimeoutError):
            job.run(partial)
        with self.assertRaises(gate.Denied):
            job.run(self.review)
        self.assertFalse(self.marker.exists())

    def test_denies_missing_validator_and_bad_plan(self):
        for roles in ((), ("unknown",), ("deliver-code-reviewer",) * 2):
            with self.assertRaises(gate.Denied):
                self.job(roles)
        self.validator = self.root / "missing"
        with self.assertRaisesRegex(gate.Denied, "schema"):
            self.job().run(self.review)
        self.assertFalse(self.marker.exists())

    def test_retry_requires_both_events_in_order(self):
        def retry(task):
            rows = self.review(task)
            opened, response = rows[1:3]
            second = dict(response, hook_id="second", stderr=json.dumps(
                dict(json.loads(response["stderr"]), active=True)))
            response.update(exit_code=2, outcome="error")
            rows[3:3] = [dict(opened, hook_id="second"), second]
            if change == "reused":
                rows[3]["hook_id"] = second["hook_id"] = "h"
            if change == "silent":
                second["stderr"] = ""
            if change == "wrong-flag":
                second["stderr"] = response["stderr"]
            if change == "third":
                rows[3:3] = [opened, response]
            return rows

        for change in ("reused", "silent", "wrong-flag", "third"):
            with self.subTest(change=change), self.assertRaises(gate.Denied):
                self.job().run(retry)
            self.assertFalse(self.marker.exists())
        change = "corrected"
        self.job().run(retry)
        self.assertTrue(self.marker.exists())

    def test_recorded_host_contract(self):
        import check_admission122 as check
        rows = json.loads(Path(__file__).with_name("admission122.json").read_text())["cases"]
        self.assertEqual(set(rows), set(check.ALL))
        check.verify_results(rows)
        rows["missing-git"]["traces"][0]["written"] = False
        with self.assertRaises(ValueError):
            check.verify_results(rows)
