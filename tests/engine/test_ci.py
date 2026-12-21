from datetime import datetime, timedelta, timezone
import subprocess
import unittest
from unittest.mock import patch

import harness
from deliver_engine import ci, publish


class Checks(unittest.TestCase):
    def setUp(self):
        self.state = dict(pushed_sha="a"*40, branch="feature", base="release/test",
                          mr_id="1", forge="github", journal=[{}], config={})
        self.pr = dict(headRefOid="a"*40, baseRefName="release/test", baseRef={"branchProtectionRule": None})
        self.rules = []
        self.checks = [dict(context="lint", state="SUCCESS")]
        self.pinned = []

    def api(self, *args):
        if args[1] == "pr":
            return dict(self.pr, statusCheckRollup=self.checks)
        if args[2] == "graphql":
            return {"data": {"repository": {"pullRequest": self.pr}}}
        if "check-runs" in args[2]:
            return {"check_runs": self.pinned}
        self.assertIn("release%2Ftest", args[2])
        return self.rules

    def observe(self):
        with patch.object(publish, "_api", self.api):
            return publish.observe(self.state)

    def test_require_union_and_pinned_app(self):
        self.state["config"]["required_checks"] = ["unit"]
        self.pr["baseRef"]["branchProtectionRule"] = dict(
            requiresStatusChecks=True, requiredStatusChecks=[dict(context="classic", app=None)])
        self.rules = [dict(type="required_status_checks", parameters=dict(
            required_status_checks=[dict(context="secure", integration_id=10)]))]
        self.assertEqual(self.observe(), dict(status="running", missing_checks=["classic", "secure", "unit"]))
        self.checks.extend(dict(name=n, status="COMPLETED", conclusion="SUCCESS")
                           for n in ("classic", "secure", "unit"))
        self.pinned.append(dict(name="secure", head_sha="a"*40, app=dict(id=11), conclusion="success"))
        self.assertEqual(self.observe()["missing_checks"], ["secure"])
        self.pinned[0]["app"]["id"] = 10
        self.assertEqual(self.observe()["status"], "success")
        self.checks[-1]["conclusion"] = "SKIPPED"
        self.assertEqual(self.observe()["missing_checks"], ["unit"])

    def test_unprotected_repo_waits_for_stable_set(self):
        first = self.observe()
        self.assertEqual(first["status"], "running")
        self.state["journal"].append(dict(evidence=first))
        self.assertEqual(self.observe()["status"], "running")
        first["candidate_since"] = (datetime.now(timezone.utc) - timedelta(seconds=16)).isoformat()
        self.assertEqual(self.observe()["status"], "success")
        self.checks.append(dict(context="test", state="SUCCESS"))
        self.assertEqual(self.observe()["status"], "running")

    def test_fail_closed(self):
        self.pr["baseRefName"] = "elsewhere"
        with self.assertRaisesRegex(ValueError, "head or base changed"):
            self.observe()
        for config in (dict(required_checks="lint"), dict(required_checks=["", "ok"]),
                       dict(failure_checks={"lint":"guess"})):
            with self.assertRaises(ValueError):
                ci.validate_config(config)

    def test_diagnose_explicit_evidence_only(self):
        self.checks = [dict(context="flake-detector", state="FAILURE")]
        self.assertEqual(self.observe()["failure_kind"], "unknown")
        for kind in ("code", "flaky", "infrastructure"):
            self.state["config"]["failure_checks"] = {"flake-detector": kind}
            observation = self.observe()
            self.assertEqual(observation["failure_kind"], kind)
            self.assertEqual(observation["failure_evidence"][0]["check"], "flake-detector")
        self.checks.append(dict(name="test", status="COMPLETED", conclusion="FAILURE"))
        self.assertEqual(self.observe()["failure_kind"], "unknown")
        self.checks = [dict(name="runner", status="COMPLETED", conclusion="STARTUP_FAILURE")]
        self.assertEqual(self.observe()["failure_kind"], "infrastructure")

    @patch("deliver_engine.ci.time.sleep")
    @patch("subprocess.run")
    def test_retry_only_transient_github_reads(self, run, sleep):
        transient = subprocess.CalledProcessError(1, "gh", stderr="HTTP 503")
        run.side_effect = [transient, subprocess.TimeoutExpired("gh", 90),
                           subprocess.CompletedProcess("gh", 0, stdout="[]")]
        self.assertEqual(publish._api("gh", "pr", "view"), [])
        self.assertEqual([x.args[0] for x in sleep.call_args_list], [1, 2])
        for command, error, count in [
            (("gh", "run", "list"), transient, 3),
            (("gh", "pr", "view"), subprocess.CalledProcessError(1, "gh", stderr="HTTP 403"), 1),
            (("gh", "pr", "create"), transient, 1),
            (("gh", "api", "graphql", "-f", "query=mutation"), transient, 1),
            (("glab", "api", "projects"), transient, 1),
        ]:
            run.reset_mock()
            run.side_effect = error
            with self.assertRaises(ValueError):
                publish._api(*command)
            self.assertEqual(run.call_count, count)
