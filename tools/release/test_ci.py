import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ci


class Run(unittest.TestCase):
    def setUp(self):
        self.sha = "a" * 40
        self.run = dict(id=1, head_sha=self.sha, path=".github/workflows/engine.yml",
                        event="push", head_repository={"full_name": ci.REPO},
                        status="completed", conclusion="success", run_attempt=1)
        self.jobs = [dict(name=name, run_id=1, head_sha=self.sha, status="completed",
                          conclusion="success", steps=[dict(name="tests", conclusion="success")])
                     for name in ci.JOBS]

    def check(self, last=None):
        data = dict(jobs=self.jobs, total_count=len(self.jobs))
        return ci.check(1, self.sha, Mock(side_effect=[self.run, data, last or self.run]))[0]

    def test_exact_run(self):
        self.assertTrue(self.check())
        self.jobs.pop()
        self.assertFalse(self.check())

    def test_wrong_origin_or_revision(self):
        for key in ("event", "head_sha", "path"):
            with self.subTest(key), self.assertRaises(ValueError):
                saved = self.run[key]
                self.run[key] = "other"
                try:
                    self.check()
                finally:
                    self.run[key] = saved

    def test_duplicate_and_changed_attempt(self):
        with self.assertRaises(ValueError):
            self.check(dict(self.run, run_attempt=2))
        self.jobs.append(self.jobs[0])
        with self.assertRaises(ValueError):
            self.check()

    def test_runner_and_test_failure(self):
        job = self.jobs[0]
        job.update(status="queued", conclusion=None, steps=[])
        self.assertIn("no runner", ci.diagnosis(job))
        job.update(status="completed", conclusion="cancelled")
        self.assertIn("cause unknown", ci.diagnosis(job))
        job.update(conclusion="failure", steps=[dict(name="tests", conclusion="failure")])
        self.assertEqual(ci.diagnosis(job), "failed step: tests")
        self.assertFalse(self.check())

    def test_skipped_step(self):
        self.jobs[0]["steps"][0]["conclusion"] = "skipped"
        self.assertFalse(self.check())

    def test_workflow_inventory(self):
        source = (Path(__file__).resolve().parents[2] / ".github/workflows/engine.yml").read_text()
        self.assertIn("push:\n    branches: ['**']", source)
        self.assertNotIn("tags:", source)
        for job in ci.JOBS:
            for runner in ci.RUNNERS:
                job = job.replace(runner, "${{ matrix.runner }}")
            self.assertIn("name: " + job + "\n", source)

    def test_performance_bound_to_workflow_commit(self):
        source = (Path(__file__).resolve().parents[2] / ".github/workflows/performance.yml").read_text()
        self.assertIn('"$bench" run "$a" "$b" "$GITHUB_SHA" "$work/raw"', source)
        self.assertIn('-- report samples "$GITHUB_SHA" >> "$GITHUB_STEP_SUMMARY"', source)

    def test_linux_executable_fixtures_run_serially(self):
        source = (Path(__file__).resolve().parents[2] / ".github/workflows/engine.yml").read_text()
        rust = source.split("  rust-reader:\n", 1)[1].split("  signed-update:\n", 1)[0]
        self.assertIn("RUST_TEST_THREADS: ${{ matrix.runner == 'macos-15' && '4' || '1' }}", rust)
        self.assertIn('\n          "$RUNNER_TEMP/check"\n', rust)
