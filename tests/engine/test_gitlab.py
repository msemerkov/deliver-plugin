"""GitLab evidence from paginated, local API fixtures."""
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import harness
from deliver_engine import publish


class GitLabChecks(unittest.TestCase):
    def setUp(self):
        self.sha = "a" * 40
        self.state = dict(pushed_sha=self.sha, mr_id="8", forge="gitlab", base="main",
                          config=dict(required_checks=["unit", "lint"]))
        self.mr = dict(sha=self.sha, target_branch="main")
        self.pipeline = dict(id=19, sha=self.sha, status="success")
        self.pipelines = [self.pipeline, dict(self.pipeline, id=18)]
        self.jobs = [self.job(23, "unit"), self.job(22, "lint")]
        self.calls = []

    def job(self, number, name, status="success"):
        return dict(id=number, name=name, status=status, commit=dict(id=self.sha),
                    pipeline=dict(id=19, sha=self.sha))

    def api(self, *args):
        self.assertEqual(args[:2], ("glab", "api"))
        url = urlsplit(args[2])
        self.calls.append(url.path)
        if url.path == "projects/:fullpath/merge_requests/8":
            return self.mr.copy()
        query = parse_qs(url.query)
        if url.path == "projects/:fullpath/merge_requests/8/pipelines":
            rows = self.pipelines
        else:
            self.assertEqual(url.path, "projects/:fullpath/pipelines/19/jobs")
            self.assertEqual(query.get("include_retried"), ["false"])
            rows = self.jobs
        start = (int(query.get("page", ["1"])[0]) - 1) * 100
        return rows[start:start+100]

    def observe(self, api=None):
        with patch.object(publish, "_api", api or self.api):
            return publish.observe(self.state)

    def test_pipeline_success_is_not_job_success(self):
        for status in ("skipped", "failed", "canceled", "manual", "pending", "running"):
            with self.subTest(status=status):
                self.jobs[0].update(status=status, allow_failure=True)
                self.assertNotEqual(self.observe()["status"], "success")
        self.jobs.pop(0)
        self.assertEqual(self.observe()["missing_checks"], ["unit"])

    def test_retry_uses_current_jobs(self):
        self.jobs[0] = self.job(24, "unit", "failed")
        self.assertEqual(self.observe()["status"], "failed")
        self.jobs[0] = self.job(25, "unit")
        self.assertEqual(self.observe()["status"], "success")
        self.jobs[0] = self.job(26, "unit", "running")
        self.assertNotEqual(self.observe()["status"], "success")

    def test_failed_or_stale_pipeline(self):
        self.pipeline["status"] = "failed"
        self.assertEqual(self.observe()["status"], "failed")
        self.pipelines = [dict(self.pipeline, status="success", sha="b"*40)]
        self.assertEqual(self.observe()["status"], "running")
        self.assertFalse(any(c.endswith("/jobs") for c in self.calls))

    def test_incomplete_or_stale_response(self):
        for change in (dict(commit=dict(id="b"*40)), dict(pipeline=dict(id=18, sha=self.sha)),
                       dict(pipeline=dict(id=19, sha="b"*40)), dict(id=None), dict(name=None),
                       dict(status=None), dict(commit=None), dict(pipeline=None)):
            with self.subTest(change=change):
                self.jobs[0] = dict(self.job(23, "unit"), **change)
                with self.assertRaises(ValueError):
                    self.observe()
        self.pipelines.append({"id": 21})
        with self.assertRaisesRegex(ValueError, "pipeline"):
            self.observe()

    def test_pages(self):
        self.pipelines[:0] = [dict(self.pipeline, sha="b"*40, id=n) for n in range(120, 20, -1)]
        self.jobs[:0] = [self.job(n, "other") for n in range(125, 25, -1)]
        self.assertEqual(self.observe()["status"], "success")
        self.assertGreaterEqual(sum(c.endswith("/jobs") for c in self.calls), 2)
        self.jobs.append(self.job(21, "unit", "failed"))
        self.assertNotEqual(self.observe()["status"], "success")

    def test_api_loss_or_drift_during_job_lookup(self):
        def unstable(*args):
            result = self.api(*args)
            if "/jobs" in args[2]:
                if fault == "offline":
                    raise ValueError("offline")
                if fault == "head":
                    self.mr["sha"] = "b"*40
                if fault == "new pipeline":
                    self.pipelines.insert(0, dict(self.pipeline, id=40))
            return result
        for fault in ("offline", "head", "new pipeline"):
            with self.subTest(fault=fault), self.assertRaises(ValueError):
                self.mr["sha"] = self.sha
                self.observe(unstable)

    def test_new_pipeline_during_last_job_read(self):
        def replace(*args):
            result = self.api(*args)
            if "/jobs?" in args[2] and sum(c.endswith("/jobs") for c in self.calls) == 2:
                self.pipelines.insert(0, dict(self.pipeline, id=30, status="running"))
            return result
        with self.assertRaisesRegex(ValueError, "pipeline changed"):
            self.observe(replace)

    def test_missing_target_branch(self):
        del self.mr["target_branch"]
        with self.assertRaisesRegex(ValueError, "base changed"):
            self.observe()

    def test_job_retry_during_observation(self):
        def retry(*args):
            result = self.api(*args)
            if "/jobs?" in args[2]:
                self.jobs[0] = self.job(24, "unit", "running")
            return result
        with self.assertRaisesRegex(ValueError, "jobs changed"):
            self.observe(retry)

    def test_mr_reports_new_head_pipeline(self):
        self.mr["head_pipeline"] = dict(self.pipeline, id=22)
        with self.assertRaisesRegex(ValueError, "pipeline changed"):
            self.observe()

    def test_repeated_page_and_truncation(self):
        self.jobs = [self.job(n, "other") for n in range(100, 0, -1)]
        with patch("deliver_engine.gitlab.MAX_PAGES", 1), self.assertRaisesRegex(ValueError, "incomplete job"):
            self.observe()
        self.jobs.append(self.jobs[0])
        with self.assertRaisesRegex(ValueError, "duplicate job"):
            self.observe()

    def test_no_requirements(self):
        self.state["config"] = {}
        self.assertEqual(self.observe()["status"], "success")
        self.assertFalse(any(c.endswith("/jobs") for c in self.calls))
