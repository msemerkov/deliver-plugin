import unittest

import harness
from deliver_engine import metrics, outcome, store


class Outcome(unittest.TestCase):
    def test_delivery_needs_all_evidence(self):
        for step, ci, pr, expected in (
                ("done", "success", "open", "awaiting_merge"),
                ("done", "success", "closed", "closed"),
                ("done", "success", "merged", "completed"),
                ("ci", "running", "merged", "in_progress"),
                ("ci", "failed", "merged", "blocked"),
                ("ci", "canceled", "merged", "blocked"),
                ("implement", "success", "merged", "in_progress")):
            with self.subTest(step=step, ci=ci, pr=pr):
                state = dict(step=step, ci_status=ci, branch="test", session_id="demo",
                             route="light", spec_order="code-first")
                observation = dict(pr_status=pr)
                if pr == "merged":
                    observation["merged_at"] = "2026-12-21T18:43:05Z"
                outcome.update(state, observation)
                self.assertEqual(state["delivery_status"], expected)
                self.assertEqual(store.progress(state)["delivery_status"], expected)

    def test_legacy_and_invalid_evidence(self):
        state = dict(step="done", ci_status="success")
        self.assertEqual(outcome.status(state), "unverified")
        with self.assertRaisesRegex(ValueError, "invalid_merge_evidence"):
            outcome.update(state, {"pr_status": "merged"})

    def test_report_distinguishes_merged_from_green(self):
        rows = [dict(status="done", delivery_status=status, ci_status="success", pr_status=pr)
                for status, pr in [("completed", "merged"), ("awaiting_merge", "open")]]
        report = metrics.summarize(rows, None)
        self.assertEqual(report["ci_status"], {"success": 2})
        self.assertEqual(report["pr_status"], {"open": 1, "merged": 1})
        self.assertEqual(report["delivery_status"], {"completed": 1, "awaiting_merge": 1})
