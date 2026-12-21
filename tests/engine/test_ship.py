import argparse
import unittest
from contextlib import nullcontext
from unittest.mock import patch

import harness  # Load the checkout's engine.
from deliver_engine import cli, publish


class Ship(unittest.TestCase):
    def test_poll_until_success_without_republish(self):
        states = [dict(flow_id="demo", step=step, revision=rev)
                  for rev, step in enumerate(("publish", "ci", "ci", "ci", "done"))]
        states[2]["ci_status"] = "pending"
        states[3]["ci_status"] = "running"
        states[4]["ci_status"] = "success"
        args = argparse.Namespace(flow="demo", rev=0, shadow=False, polls=5)
        with patch.object(cli.store, "lock", return_value=nullcontext()), \
             patch.object(cli.store, "load", side_effect=states[:-1]), \
             patch.object(cli, "update", side_effect=states[1:]) as update, \
             patch.object(cli.time, "sleep") as sleep:
            self.assertEqual(cli.ship(args)["step"], "done")
            self.assertEqual([c.args[0].type for c in update.call_args_list],
                             ["published", "ci", "ci", "ci"])
            self.assertEqual(sleep.call_count, 2)

    def test_labels_verified_for_matching_head(self):
        for forge, data, head in (
            ("github", {"labels": [{"name": "feature"}]}, "headRefOid"),
            ("gitlab", {"labels": ["feature"]}, "sha"),
        ):
            state = dict(forge=forge, config={"labels": ["feature"]})
            data[head] = "approved"
            with self.subTest(forge=forge), patch.object(publish, "_api", return_value=data):
                publish._check_labels(state, "1", "approved")
                with self.assertRaisesRegex(ValueError, "head changed"):
                    publish._check_labels(state, "1", "changed")
                data["labels"] = []
                with self.assertRaisesRegex(ValueError, "missing request labels"):
                    publish._check_labels(state, "1", "approved")

    def test_label_restart_tracks_latest_workflow_for_head(self):
        state = dict(forge="github", base="main", branch="fix/test", pushed_sha="a"*40, mr_id="2")

        def job(i):
            return dict(workflowName="same display name", status="COMPLETED", conclusion="CANCELLED",
                        detailsUrl=f"https://github.com/x/y/actions/runs/{i}/job/33")

        def run(i, workflow, number, outcome):
            return dict(databaseId=i, workflowDatabaseId=workflow, headSha=state["pushed_sha"],
                        headBranch=state["branch"], event="pull_request", number=number, attempt=1,
                        status="completed" if outcome else "in_progress", conclusion=outcome,
                        updatedAt="2026-12-21T14:23:36Z")

        checks = [job(10), job(20), job(11), job(21)]
        pr = dict(headRefOid=state["pushed_sha"], statusCheckRollup=checks)
        runs = [run(11, 1, 8, "success"), run(10, 1, 7, "cancelled"),
                run(20, 2, 7, "cancelled"), run(21, 2, 8, "success")]
        runs.append(dict(run(22, 2, 9, "failure"), headSha="b"*40))

        protection = {"data": {"repository": {"pullRequest": dict(
            headRefOid=state["pushed_sha"], baseRefName="main", baseRef={"branchProtectionRule": None})}}}

        def observe():
            with patch.object(publish, "_api", side_effect=[pr, runs, protection, [], pr]):
                return publish.observe(state)

        self.assertEqual(observe(), dict(status="success", run_ids=[11, 21],
                                         completed_at="2026-12-21T14:23:36Z"))
        checks.pop()
        self.assertEqual(observe()["status"], "running")
        checks.append(job(21))
        runs[3] = run(21, 2, 8, "")
        self.assertEqual(observe()["status"], "running")
        runs[3] = run(21, 2, 8, "failure")
        self.assertEqual(observe()["status"], "failed")
        runs[3] = run(21, 2, 8, "success")
        checks.append(dict(state="FAILURE"))
        self.assertEqual(observe()["status"], "failed")
        checks.pop()
        with patch.object(publish, "_api", side_effect=[pr, runs, protection, [], {"headRefOid": "c"*40}]):
            with self.assertRaisesRegex(ValueError, "head changed"):
                publish.observe(state)

    def test_cancel_grace_and_real_cancel(self):
        for statuses in (["canceled", "running", "success"], ["canceled"] * 3):
            states = [dict(flow_id="demo", step="ci", forge="github", revision=i) for i in range(3)]
            args = argparse.Namespace(flow="demo", rev=0, shadow=False, polls=5)
            results = [dict(ci_status=v, revision=i+1) for i, v in enumerate(statuses)]
            with patch.object(cli.store, "lock", return_value=nullcontext()), \
                 patch.object(cli.store, "load", side_effect=states), \
                 patch.object(cli, "update", side_effect=results), patch.object(cli.time, "sleep") as sleep:
                self.assertEqual(cli.ship(args), results[-1])
                self.assertEqual(sleep.call_count, 2)
