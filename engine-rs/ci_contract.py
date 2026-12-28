"""Offline forge replay. No host credentials, installed forge tools or remote repositories."""

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from context_contract import PY, RUST, Sandbox
from deliver_engine import measurement, publish, store

import intake_contract as intake
import test_ci
import test_concurrent_runs
import test_gitlab


class Recorded:
    """Capture each Python adapter request and replay in a test-only Rust process."""

    @classmethod
    def setUpClass(cls):
        cls.binary = intake.crash_binary()

    def observe(self, api=None):
        tape = []

        def record(*args):
            row = dict(args=args)
            tape.append(row)
            try:
                row["data"] = deepcopy((api or self.api)(*args))
                return row["data"]
            except ValueError as exc:
                row["error"] = str(exc)
                raise

        with patch.object(publish, "_api", record):
            try:
                expected = {"Ok": publish.observe(self.state)}
            except ValueError as exc:
                expected = {"Err": str(exc)}
        request = json.dumps(dict(state=self.state, tape=tape))
        result = subprocess.run(
            [self.binary, "--ignored", "--exact", "ci::replay", "--nocapture"],
            input=request,
            text=True,
            capture_output=True,
            timeout=10,
            env=dict(os.environ, PATH="/nonexistent"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        actual = json.loads(result.stdout.split("REPLAY ")[1].splitlines()[0])
        if "candidate_since" in expected.get("Ok", {}):
            prior = self.state["journal"][-1].get("evidence", {})
            if prior.get("candidate") != expected["Ok"]["candidate"]:
                from datetime import datetime

                a, b = [datetime.fromisoformat(r["Ok"]["candidate_since"]) for r in (expected, actual)]
                actual["Ok"]["candidate_since"] = expected["Ok"]["candidate_since"]
                self.assertLess(abs((b - a).total_seconds()), 10)
        self.assertEqual(expected, actual)
        if "Err" in expected:
            raise ValueError(expected["Err"])
        return expected["Ok"]


class Rules(Recorded, test_ci.Checks):
    test_retry_only_transient_github_reads = None

    def test_check_run_without_identity_fields_matches_oracle(self):
        self.checks = [dict(name="lint", detailsUrl="https://build/job/lint",
                            status="COMPLETED", conclusion="SUCCESS")]
        first = self.observe()
        self.assertEqual(first["status"], "running")
        first["candidate_since"] = "2020-01-01T00:00:00Z"
        self.state["journal"].append(dict(evidence=first))
        self.assertEqual(self.observe()["status"], "success")


class Actions(Recorded, test_concurrent_runs.ConcurrentRuns):
    test_pr_checks_exit_codes = None

    def test_failed_checks_query_does_not_confirm_ci(self):
        def offline(*args):
            if args[:3] == ("gh", "pr", "checks"):
                raise ValueError("forge unavailable")
            return self.api(*args)

        with self.assertRaisesRegex(ValueError, "forge unavailable"):
            self.observe(offline)


class GitLab(Recorded, test_gitlab.GitLabChecks):
    def test_repeated_page_and_truncation(self):
        self.jobs = [self.job(n, "other") for n in range(1, 1001)]
        with self.assertRaisesRegex(ValueError, "incomplete job"):
            self.observe()
        self.jobs[100] = self.jobs[0]
        with self.assertRaisesRegex(ValueError, "duplicate job"):
            self.observe()


STUB = r"""
import json, sys
from pathlib import Path
path = Path(__file__).parent / "queue.json"
queue = json.loads(path.read_text())
args = [Path(sys.argv[0]).name, *sys.argv[1:]]
if not queue or queue[0][0] != args:
    path.with_suffix(".error").write_text(str(args))
    sys.exit(2)
_, data, code, stderr = queue.pop(0)
path.write_text(json.dumps(queue))
if path.with_suffix(".edit").exists():
    Path("product").write_text("concurrent edit")
if path.with_suffix(".switch").exists():
    import subprocess
    subprocess.check_call(["git", "remote", "set-url", "origin", "other.git"])
print(json.dumps(data))
print(stderr, file=sys.stderr)
sys.exit(code)
"""


class Flow(Sandbox):
    maxDiff = None

    def start(self, forge="github", required=("lint",)):
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        self.tools = self.root / "tools"
        self.tools.mkdir()
        (self.tools / "git").symlink_to(shutil.which("git"))
        for tool in ("gh", "glab"):
            exe = self.tools / tool
            exe.write_text("#!" + sys.executable + " -I\n" + STUB)
            exe.chmod(0o700)
        self.queue = self.tools / "queue.json"
        config = self.root / "config.json"
        config.write_text(
            json.dumps(
                dict(
                    product=["product"],
                    tests=["test.py"],
                    test=["true"],
                    notifications=False,
                    required_checks=required,
                    failure_checks={"lint": "code"},
                )
            )
        )
        store.STATE.parent.mkdir(parents=True)
        (store.STATE.parent / "plan.md").write_text("approved")
        subprocess.check_output(
            [
                PY,
                "init",
                "--config",
                config,
                "--forge",
                forge,
                "--base",
                "main",
                "--route",
                "light",
                "--class",
                "patch",
                "--host",
                "test",
            ]
        )
        s = store.load(store.STATE)
        self.sha = s["before"]["head"]
        self.flow = s["flow_id"]
        proof = dict(
            snapshot=s["snapshot"],
            spec_hash=s["spec_hash"],
            contract_hash=s["contract_hash"],
            base=s["diff_base"],
            flow_id=self.flow,
        )
        s["journal"][-1]["next_step"] = "gate_b"
        s.update(step="publish")
        store.append(s, "approve", "a" * 64, "approve", "gate_b", "operator")
        s["journal"][-1]["evidence"] = proof
        s.update(step="ci", mr_id="7", pushed_sha=self.sha)
        s["gates"]["gate_b"] = "approved"
        store.append(s, "pub", "b" * 64, "published", "publish", "operator")
        s["journal"][-1]["evidence"] = dict(proof, pushed_sha=self.sha, mr_id="7")
        store.persist(s)

    def invoke(self, binary, args, tape):
        self.queue.write_text(json.dumps(tape))
        env = dict(
            os.environ,
            PATH=str(self.tools)
            if binary == RUST
            else str(self.tools) + os.pathsep + os.environ["PATH"],
        )
        proc = subprocess.run([binary, *args], text=True, env=env, capture_output=True, timeout=40)
        self.assertFalse(self.queue.with_suffix(".error").exists(), proc)
        self.assertEqual(json.loads(self.queue.read_text()), [], proc)
        self.assertIn(proc.returncode, (0, 1), proc)
        return proc.returncode, json.loads(proc.stderr if proc.returncode else proc.stdout)

    def args(self, run=False):
        rev = str(store.load(store.STATE)["revision"])
        return [
            "--compact",
            *(["run", "--polls", "1"] if run else ["event", "ci"]),
            "--flow",
            self.flow,
            "--rev",
            rev,
            "--id",
            "sample-" + rev,
        ]

    def pair(self, args, tape, error=None):
        before = store.STATE.read_bytes()

        def call(binary):
            code, result = self.invoke(binary, args, tape)
            self.assertEqual(code, int(bool(error)), result)
            if error:
                self.assertEqual(result["reason"], error)
            state = store.load(store.STATE)
            if error or "--dry-run" in args:
                self.assertEqual(before, store.STATE.read_bytes())
            elif before != store.STATE.read_bytes():
                self.assertEqual(
                    json.loads((store.STATE.parent / "progress.json").read_bytes()),
                    store.progress(state),
                )
                self.assertEqual(
                    json.loads(next((self.main / ".git/deliver-metrics").glob("*.json")).read_bytes()),
                    measurement.project(state),
                )
                for row in state["journal"][len(json.loads(before)["journal"]) :]:
                    row.pop("at")
            return result, state

        expected = call(PY)
        store.STATE.write_bytes(before)
        actual = call(RUST)
        self.assertEqual(expected, actual)
        self.assert_main_intact()
        return actual[0]

    def github(self, status="SUCCESS", pr="OPEN"):
        from deliver_engine.ci import RULE_QUERY

        view = dict(
            headRefOid=self.sha, state=pr, statusCheckRollup=[dict(context="lint", state=status)]
        )
        if pr == "MERGED":
            view["mergedAt"] = "2026-01-01T10:00:00Z"
        tape = [
            (
                ["gh", "pr", "view", "7", "--json", "headRefOid,statusCheckRollup,state,mergedAt"],
                view,
                0,
                "",
            )
        ]
        if status == "SUCCESS":
            rule = dict(headRefOid=self.sha, baseRefName="main", baseRef=dict(branchProtectionRule=None))
            tape.extend(
                [
                    (
                        [
                            "gh",
                            "api",
                            "graphql",
                            "-f",
                            "query=" + RULE_QUERY,
                            "-F",
                            "owner={owner}",
                            "-F",
                            "repo={repo}",
                            "-F",
                            "number=7",
                        ],
                        dict(data=dict(repository=dict(pullRequest=rule))),
                        0,
                        "",
                    ),
                    (["gh", "api", "repos/{owner}/{repo}/rules/branches/main?per_page=100"], [], 0, ""),
                ]
            )
        return tape

    def test_event(self):
        self.start()
        args = self.args()
        result = self.pair(args, self.github())
        self.assertEqual(result["delivery_status"], "awaiting_merge")
        self.assertTrue(self.invoke(RUST, args, [])[1]["duplicate"])

    def bind_origin(self):
        state = store.load(store.STATE)
        binding = [state[k] for k in ("flow_id", "snapshot", "branch", "base", "forge")]
        state["publication"] = dict(binding=binding + [hashlib.sha256(str(self.remote).encode()).hexdigest()])
        store.persist(state)

    def reject_origin(self, args, tape=()):
        before = store.STATE.read_bytes()
        code, result = self.invoke(RUST, args, tape)
        self.assertEqual((code, result.get("reason")), (1, "publication_origin_changed"))
        self.assertEqual(store.STATE.read_bytes(), before)

    def test_origin_before_ci(self):
        self.start()
        self.bind_origin()
        self.git("remote", "set-url", "origin", "other.git")
        for args in (self.args(), self.args(True), ["ship", *self.args(True)[2:-2]],
                     ["resume"], ["reconcile"]):
            with self.subTest(args=args):
                self.reject_origin(args)

    def test_origin_during_ci(self):
        self.start()
        self.bind_origin()
        self.queue.with_suffix(".switch").touch()
        self.reject_origin(self.args(), self.github(pr="MERGED"))

    def test_origin_after_fix_ci(self):
        self.start()
        self.bind_origin()
        state = store.load(store.STATE)
        state["config"]["failure_checks"] = {}
        store.persist(state)
        self.assertEqual(self.invoke(RUST, self.args(), self.github("FAILURE"))[1]["step"], "ci")
        args = self.args()
        args[2] = "fix_ci"
        self.assertEqual(self.invoke(RUST, args, [])[1]["step"], "implement")
        self.git("remote", "set-url", "origin", "other.git")
        for args in (["resume"], ["reconcile"]):
            self.reject_origin(args)

    def test_status_context_identity(self):
        self.start(required=())
        tape = self.github()
        status = tape[0][1]["statusCheckRollup"][0]
        status.update(targetUrl="https://build/1", createdAt="2026-01-01T10:00:00Z")
        for field, value in (("targetUrl", "https://build/2"), ("createdAt", "2026-01-01T10:00:01Z")):
            self.assertEqual(self.invoke(RUST, self.args(), tape)[1]["ci_status"], "running")
            state = store.load(store.STATE)
            state["journal"][-1]["evidence"]["candidate_since"] = "2020-01-01T00:00:00Z"
            store.persist(state)
            status[field] = value
            self.assertEqual(self.invoke(RUST, self.args(), tape)[1]["ci_status"], "running")
        state = store.load(store.STATE)
        state["journal"][-1]["evidence"]["candidate_since"] = "2020-01-01T00:00:00Z"
        store.persist(state)
        self.assertEqual(self.invoke(RUST, self.args(), tape)[1]["ci_status"], "success")

    def test_check_run_identity(self):
        self.start(required=())
        self.bind_origin()
        tape = self.github()
        run = dict(name="lint", status="COMPLETED", conclusion="SUCCESS",
                   detailsUrl="https://build/job/lint", workflowName="",
                   startedAt="2026-01-01T10:00:00Z", completedAt="2026-01-01T10:00:03Z")
        tape[0][1]["statusCheckRollup"] = [run]

        def sample():
            return self.invoke(RUST, self.args(), tape)[1]["ci_status"]

        def age():
            state = store.load(store.STATE)
            state["journal"][-1]["evidence"]["candidate_since"] = "2020-01-01T00:00:00Z"
            store.persist(state)

        self.assertEqual(sample(), "running")
        for field, value in (("startedAt", "2026-01-01T10:00:01Z"),
                             ("completedAt", "2026-01-01T10:00:04Z"),
                             ("workflowName", "external")):
            age()
            run[field] = value
            self.assertEqual(sample(), "running", field)
        age()
        self.assertEqual(sample(), "success")

    def test_reconcile(self):
        self.start()
        self.pair(["reconcile", "--dry-run"], self.github(pr="MERGED"))
        result = self.pair(["reconcile"], self.github(pr="MERGED"))
        self.assertEqual(result["delivery_status"], "completed")
        self.assertFalse(self.pair(["reconcile"], self.github(pr="MERGED"))["changed"])

    def test_poll(self):
        self.start()
        result = self.pair(self.args(run=True), self.github("PENDING"))
        self.assertEqual((result["operation"], result["observations"]), ("ci", 1))
        self.pair(self.args(run=True), self.github())

    def test_gitlab(self):
        self.start("gitlab")
        path = "projects/:fullpath/merge_requests/7"

        def read(p, d):
            return (["glab", "api", p], d, 0, "")

        pipe = dict(id=19, sha=self.sha, status="success")
        latest = read(path + "/pipelines?per_page=100&page=1", [pipe])
        job = dict(id=22, name="lint", status="success", commit={"id": self.sha}, pipeline=pipe)
        jobs = read(
            "projects/:fullpath/pipelines/19/jobs?include_retried=false&per_page=100&page=1", [job]
        )
        self.pair(["reconcile"], [], "no_reconcilable_github_publication")
        self.pair(
            self.args(), [latest, jobs, read(jobs[0][2], [dict(job, id=23)])], "required jobs changed"
        )
        result = self.pair(
            self.args(run=True),
            [
                latest,
                jobs,
                jobs,
                latest,
                read(path, dict(sha=self.sha, target_branch="main", head_pipeline=pipe)),
            ],
        )
        self.assertEqual(result["delivery_status"], "unverified")

    def test_failed_read(self):
        self.start()
        first = self.github()[0][0]
        self.pair(self.args(), [(first, {}, 1, "HTTP 403")], "gh pr failed; verify remote state")
        self.pair(self.args(), [(first, {}, 1, "HTTP 503")] + self.github())

    def test_head(self):
        self.start()
        tape = self.github()
        tape[0][1]["headRefOid"] = "f" * 40
        self.pair(self.args(), tape[:1], "PR head changed")

    def test_late_success(self):
        self.start()
        self.assertEqual(self.pair(self.args(), self.github("FAILURE"))["step"], "implement")
        self.assertEqual(self.pair(["reconcile"], self.github())["step"], "done")

    def test_preserve_fix(self):
        self.start()
        self.pair(self.args(), self.github("FAILURE"))
        Path("product").write_text("fix")
        self.assertEqual(self.pair(["reconcile"], self.github())["step"], "implement")
        self.assertEqual(store.load(store.STATE)["previous_ci"]["status"], "success")

    def test_changed(self):
        self.start()
        Path("product").write_text("changed")
        self.pair(["reconcile"], self.github(), "published_worktree_changed")

    def test_pr_checks_exit_codes(self):
        self.start()
        branch = store.load(store.STATE)["branch"]
        link = "https://github.com/x/y/actions/runs/19/job/20"
        for code, status in ((8, "IN_PROGRESS"), (1, "FAILURE")):
            with self.subTest(code=code):
                tape = self.github("PENDING")
                tape[0][1]["statusCheckRollup"] = [
                    dict(name="lint", workflowName="build", detailsUrl=link, status="IN_PROGRESS")
                ]
                tape.extend(
                    [
                        (
                            [
                                "gh",
                                "run",
                                "list",
                                "--commit",
                                self.sha,
                                "--branch",
                                branch,
                                "--event",
                                "pull_request",
                                "--limit",
                                "100",
                                "--json",
                                "databaseId,workflowDatabaseId,number,attempt,headSha,headBranch,event,status,conclusion,createdAt,updatedAt",
                            ],
                            [],
                            0,
                            "",
                        ),
                        (
                            ["gh", "pr", "checks", "7", "--json", "name,state,link,workflow"],
                            [dict(name="lint", workflow="build", link=link, state=status)],
                            code,
                            "",
                        ),
                    ]
                )
                self.pair(self.args(), tape)

    def test_missing_check(self):
        self.start(required=["test"])
        self.assertEqual(self.pair(["reconcile"], self.github())["missing_checks"], ["test"])

    def test_quiet_period(self):
        self.start(required=[])
        before = store.STATE.read_bytes()
        code, result = self.invoke(RUST, ["sync-ci", "--dry-run"], self.github() * 2)
        self.assertEqual(code, 0, result)
        self.assertEqual(result["remote_ci"], "success")
        self.assertEqual(store.STATE.read_bytes(), before)

    def test_more_than_one_poll(self):
        self.start()
        args = self.args(run=True)
        args[3] = "2"
        result = self.pair(args, self.github("CANCELLED") + self.github())
        self.assertEqual(result["observations"], 2)

    def test_changed_during_action(self):
        self.start()
        self.queue.with_suffix(".edit").touch()
        before = store.STATE.read_bytes()
        product = Path("product")
        original = product.read_bytes()
        for binary in (PY, RUST):
            product.write_bytes(original)
            code, result = self.invoke(binary, self.args(), self.github())
            self.assertEqual((code, result["reason"]), (1, "changed_during_action"))
            self.assertEqual(store.STATE.read_bytes(), before)
            self.assertEqual(product.read_text(), "concurrent edit")

    def test_pending_publication(self):
        self.start()
        state = store.load(store.STATE)
        state["publication"] = dict(intent="push")
        store.persist(state)
        self.pair(["reconcile"], [], "no_reconcilable_github_publication")

    def test_require_approval_history(self):
        self.start()
        self.pair(self.args(), self.github("FAILURE"))
        state = store.load(store.STATE)
        state["journal"][1]["evidence"]["flow_id"] = "other"
        store.persist(state)
        self.pair(["reconcile"], self.github(), "publication_approval_history_mismatch")

    def test_require_publication_history(self):
        self.start()
        state = store.load(store.STATE)
        state["journal"][-1]["evidence"]["mr_id"] = "8"
        store.persist(state)
        self.pair(["reconcile"], self.github(), "unverified_publication_history")

    def test_origin(self):
        self.start()
        state = store.load(store.STATE)
        state["publication"] = dict(
            binding=[self.flow, state["snapshot"], state["branch"], state["base"], "github", "f" * 64]
        )
        store.persist(state)
        self.pair(["reconcile"], [], "publication_origin_changed")

    def test_pending_decision(self):
        self.start()
        state = store.load(store.STATE)
        state["step"] = "gate_b"
        state["gates"]["gate_b"] = "pending"
        store.append(state, "review", "c" * 64, "review", "ci", "engine")
        store.persist(state)
        result = self.pair(["reconcile"], self.github())
        self.assertEqual(result["step"], "gate_b")
        self.assertEqual(result["revision"], state["revision"])
        self.assertEqual(store.load(store.STATE)["previous_ci"]["status"], "success")


if __name__ == "__main__":
    unittest.main()
