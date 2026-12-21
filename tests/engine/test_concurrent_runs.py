"""PR #7 fixture: opened and labeled jobs overlap; the higher run number loses."""
import subprocess
import unittest
from unittest.mock import patch

import harness
from deliver_engine import publish


class ConcurrentRuns(unittest.TestCase):
    def setUp(self):
        self.state = dict(forge="github", branch="feature/tpl-007", base="main",
                          pushed_sha="a"*40, mr_id="7", config={"required_checks": ["lint", "test"]})
        self.runs, self.rollup, self.current = [], [], []
        self.annotation = "Canceling since a higher priority waiting request for backend-7 exists"
        self.annotation_calls = []
        self.end_head = self.state["pushed_sha"]
        self.winner = 50867256624
        self.loser = 50867256758
        self.add_run(self.loser, 21, "cancelled", "18:16:30", 157004487530)
        self.add_run(self.winner, 20, "success", "18:19:37", 157004654121)

    def add_run(self, rid, number, outcome, finished, job_id):
        self.runs.append(dict(databaseId=rid, workflowDatabaseId=123, workflowName="backend",
                              headSha=self.state["pushed_sha"], headBranch=self.state["branch"],
                              event="pull_request", number=number, attempt=1, status="completed",
                              conclusion=outcome, createdAt="2026-12-21T18:16:27Z",
                              updatedAt=f"2026-12-21T{finished}Z"))
        for index, name in enumerate(("backend-changes", "lint", "test")):
            url = f"https://github.com/x/y/actions/runs/{rid}/job/{job_id + index}"
            self.rollup.append(dict(name=name, workflowName="backend", detailsUrl=url,
                                     status="COMPLETED", conclusion=outcome.upper()))
            if rid == self.winner:
                self.current.append(dict(name=name, workflow="backend", link=url, state="SUCCESS"))

    def api(self, *args):
        if args[:2] == ("gh", "pr"):
            self.assertEqual(args[3], "7")
            if args[2] == "checks":
                return self.current
            self.assertEqual(args[2], "view")
            if args[-1] == "headRefOid":
                return dict(headRefOid=self.end_head)
            return dict(headRefOid=self.state["pushed_sha"], statusCheckRollup=self.rollup,
                        state="MERGED", mergedAt="2026-12-21T18:43:05Z")
        if args[:3] == ("gh", "run", "list"):
            self.assertEqual(args[args.index("--commit")+1], self.state["pushed_sha"])
            return self.runs
        self.assertEqual(args[:2], ("gh", "api"))
        if args[2] == "graphql":
            pr = dict(headRefOid=self.state["pushed_sha"], baseRefName="main",
                      baseRef={"branchProtectionRule": None})
            return {"data": {"repository": {"pullRequest": pr}}}
        if "/annotations" in args[2]:
            self.annotation_calls.append(args[2])
            if "157004487530/annotations" in args[2] and self.annotation:
                return [{"message": self.annotation}]
            return []
        self.assertIn("/rules/branches/main", args[2])
        return []

    def observe(self):
        with patch.object(publish, "_api", self.api):
            return publish.observe(self.state)

    def test_tpl007_concurrent_cancellation(self):
        for _ in range(2):
            result = self.observe()
            self.assertEqual(result["status"], "success")
            self.assertEqual(result["pr_status"], "merged")
            self.assertEqual(result["merged_at"], "2026-12-21T18:43:05Z")
            self.assertEqual(result["run_ids"], [self.winner])
            self.assertEqual(result["superseded_run_ids"], [self.loser])
            self.assertEqual(result["completed_at"], "2026-12-21T18:19:37Z")
            self.runs.reverse()
            self.rollup.reverse()
        self.assertTrue(self.annotation_calls)

    def test_no_proof_or_manual_cancellation(self):
        for message in ("", "The operation was canceled by user"):
            self.annotation = message
            with self.subTest(message=message):
                self.assertEqual(self.observe()["status"], "canceled")

    def test_real_cancellation_without_replacement(self):
        self.runs.pop()
        del self.rollup[3:]
        self.current.clear()
        self.assertEqual(self.observe()["status"], "canceled")

    def test_other_sha_cannot_replace(self):
        self.runs[1]["headSha"] = "b"*40
        self.assertEqual(self.observe()["status"], "canceled")

    def test_unrelated_or_incomplete_pr_checks_cannot_replace(self):
        for link in ("", "https://github.com/x/y/actions/runs/42/job/15"):
            self.current[0]["link"] = link
            with self.subTest(link=link):
                self.assertNotEqual(self.observe()["status"], "success")

    def test_real_failure_cannot_be_overridden_by_older_success(self):
        self.runs[0]["conclusion"] = "failure"
        for check in self.rollup[:3]:
            check["conclusion"] = "FAILURE"
        self.assertEqual(self.observe()["status"], "failed")

    def test_mandatory_context_still_required(self):
        self.state["config"]["required_checks"].append("integration")
        result = self.observe()
        self.assertEqual(result["status"], "running")
        self.assertEqual(result["missing_checks"], ["integration"])

    def test_head_changed_during_resolution(self):
        self.end_head = "b"*40
        with self.assertRaisesRegex(ValueError, "head changed"):
            self.observe()

    def test_running_replacement_is_not_done(self):
        self.runs[1].update(status="in_progress", conclusion="")
        for check in self.rollup[3:]:
            check.update(status="IN_PROGRESS", conclusion=None)
        for check in self.current:
            check.update(state="IN_PROGRESS")
        self.assertEqual(self.observe()["status"], "running")

    def test_real_failure_in_winning_run(self):
        self.runs[1].update(conclusion="failure")
        self.rollup[-1]["conclusion"] = "FAILURE"
        self.current[-1]["state"] = "FAILURE"
        self.assertEqual(self.observe()["status"], "failed")

    def test_failed_checks_query_does_not_confirm_ci(self):
        def offline(*args):
            if args[:3] == ("gh", "pr", "checks"):
                raise ValueError("forge unavailable")
            return self.api(*args)

        with patch.object(publish, "_api", offline), self.assertRaisesRegex(ValueError, "forge unavailable"):
            publish.observe(self.state)

    def test_different_start_dates_do_not_supersede_manual_cancel(self):
        self.runs[0].update(createdAt="2026-12-22T18:16:27Z", updatedAt="2026-12-22T18:16:30Z")
        self.assertEqual(self.observe()["status"], "canceled")

    def test_external_failure_still_blocks_merged_pr(self):
        self.rollup.append(dict(context="external-policy", state="FAILURE"))
        self.assertEqual(self.observe()["status"], "failed")

    def test_external_check_appearing_after_rollup(self):
        self.current.append(dict(name="external-policy", state="FAILURE",
                                 link="https://example.test/ci", workflow=""))
        self.assertEqual(self.observe()["status"], "failed")

    @patch("subprocess.run")
    def test_pr_checks_exit_codes(self, run):
        command = ("gh", "pr", "checks", "7", "--json", "name,state,link,workflow")
        for code, state in ((1, "FAILURE"), (8, "IN_PROGRESS")):
            with self.subTest(exit=code):
                run.side_effect = subprocess.CalledProcessError(code, command, output='[{"state":"%s"}]' % state)
                self.assertEqual(publish._api(*command), [{"state": state}])
        run.side_effect = subprocess.CalledProcessError(1, command, output="")
        with self.assertRaises(ValueError):
            publish._api(*command)
