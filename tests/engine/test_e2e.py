"""Offline flow replay. Use unittest discovery with -s tests/engine."""
from pathlib import Path
import json
import os
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from deliver_engine import core, publish, workspace
from harness import Sandbox


class Crash(Exception):
    pass


class Flow(Sandbox):
    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        self.sha = None
        self.request = False
        self.status = "success"
        self.interrupt = None
        self.writes = []
        self.execute = publish._run
        runner = patch.object(publish, "_run", self.run_command)
        runner.start()
        self.addCleanup(runner.stop)

    def fake_forge(self, *args):
        if args[2] == "create":
            self.request = True
            return ""
        sha = self.sha or self.git("rev-parse", "feature/demo", cwd=self.remote)
        if args[:2] == ("gh", "api"):
            if args[2] == "graphql":
                return json.dumps({"data": {"repository": {"pullRequest": {
                    "headRefOid": sha, "baseRefName": "main", "baseRef": {"branchProtectionRule": None}}}}})
            return json.dumps([{"type": "required_status_checks",
                                "parameters": {"required_status_checks": [{"context": "test"}]}}])
        if "/pipelines?" in args[2]:
            return json.dumps([dict(id=20, sha="a"*40, status="success"),
                               dict(id=19, sha=sha, status=self.status)])
        if "/pipelines/19/jobs?" in args[2]:
            return json.dumps([dict(id=101, name="test", status="success",
                                    pipeline=dict(id=19, sha=sha), commit=dict(id=sha))])
        if args[2] == "list" or "/merge_requests?" in args[2]:
            return json.dumps([dict(number=5, headRefOid=sha, isCrossRepository=False,
                                    iid=5, sha=sha, source_project_id=1,
                                    target_project_id=1)] if self.request else [])
        if args[2] == "view":
            check = {"name": "test", "status": "COMPLETED", "conclusion": {
                "success": "SUCCESS", "manual": "ACTION_REQUIRED",
                "failed": "FAILURE", "canceled": "CANCELLED",
                "skipped": "SKIPPED", "running": None}[self.status]}
            return json.dumps(dict(headRefOid=sha, statusCheckRollup=[check]))
        return json.dumps(dict(sha=sha, target_branch="main"))

    def run_command(self, *args):
        self.trace.append(args[:3])
        action = args[1] if args[0] == "git" else args[2]
        if self.interrupt == ("before", action):
            raise Crash()
        if args[0] == "git":
            output = self.execute(*args)
        else:
            self.assertIn(args[0], ("gh", "glab"))
            output = self.fake_forge(*args)
        if action in ("commit", "push", "create"):
            self.writes.append(action)
        if self.interrupt == ("after", action):
            raise Crash()
        return output

    def snapshot(self):
        return workspace.digest(workspace.tree())

    def prepare(self, forge="github", route="light", klass="patch", order="code-first"):
        self.state = core.initial(route, klass, order, "case")
        self.state.update(branch="feature/demo", base="main", forge=forge,
                          diff_base=self.git("rev-parse", "main"), config={"message": "fix", "required_checks": ["test"]})
        steps = core.steps(route, order)
        for expected in steps[steps.index(self.state["step"]):-1]:
            self.assertEqual(self.state["step"], expected, self.trace)
            if expected == "implement":
                Path("product").write_text(" ".join((forge, route, klass, order)))
            event = dict(type=expected)
            if expected in core.GATES:
                event.update(type="approve", gate=expected, trusted=True, flow_id="case")
            if expected == "green":
                event.update(passed=True)
            if expected in ("spec_review", "review"):
                event.update(verdict="NO_OBJECTIONS", reviewers=core.reviewers(self.state))
            if expected == "red":
                event.update(expected_failure=True)
            self.event(**event)
        self.assertEqual(self.state["step"], "publish", self.trace)
        self.save()

    def event(self, **event):
        event.update(snapshot=self.snapshot(), spec_hash="plan", base=self.state["diff_base"], contract_hash="contract")
        self.trace.append((self.state["step"], event))
        try:
            self.state = core.apply(self.state, event)
        except ValueError as exc:
            self.fail(f"{exc}: {self.trace}")

    def save(self):
        self.durable = self.root / "checkpoint.json"
        self.durable.write_text(json.dumps(self.state))

    def reconcile(self):
        return publish.reconcile(self.state, self.save, self.snapshot)

    def test_cli_pilot_and_rollback(self):
        """Actual state file, lock, checks and remote. Operator and forge are simulated."""
        from deliver_engine import actions, intake, workflow

        data = Path(".agents/deliver")
        data.mkdir(parents=True)
        (data / "plan.md").write_text("approved fixture")
        config = data / "config.json"
        config.write_text(json.dumps(dict(product=["product"], tests=["test.py"],
                                          test=[sys.executable, "test.py"], message="patch")))

        def send(s, kind, **options):
            request = actions.Event(s["flow_id"], s["revision"], kind + str(s["revision"]), kind)
            return workflow.event(request, **options)

        state = workflow.initialize(intake.Start(config=str(config), route="light", klass="patch",
                                                 host="local", base="main", forge="github", data_class="fixture"))
        Path("product").write_text("new")
        state = send(state, "implement")
        Path("test.py").write_text('assert open("product").read() == "new"')
        state = send(send(state, "tests"), "green")
        role = "deliver-correctness-reviewer"
        Path(state["reports"][role]).write_text(json.dumps(dict(
            state["report_fields"], reviewer=role, verdict="NO_OBJECTIONS", issues=[])))
        state = send(state, "review")
        self.assertEqual(state["step"], "gate_b")
        os.environ["DELIVER_ENGINE"] = "legacy"
        self.assertEqual(workflow.resume(), state)
        with self.assertRaisesRegex(ValueError, "operator_terminal_required"):
            send(state, "approve")
        confirmed = []

        def confirm(s, kind):
            confirmed.append(kind)

        state = send(state, "approve", confirm=confirm)
        with self.assertRaisesRegex(ValueError, "operator_terminal_required"):
            send(state, "published")
        self.assertEqual(self.writes, [])
        self.interrupt = ("after", "push")
        with self.assertRaises(Crash):
            send(state, "published", confirm=confirm)
        self.interrupt = None
        self.assertEqual(workflow.resume()["publication"]["intent"], "push")
        state = send(state, "published", confirm=confirm)
        self.assertEqual(confirmed, ["approve", "published", "published"])
        self.assertEqual(state["step"], "ci")
        self.status = "canceled"
        state = send(state, "ci")
        self.assertEqual(state["ci_status"], "canceled")
        self.status = "running"
        state = workflow.resume()
        self.assertEqual(state["ci_status"], "running")
        self.status = "success"
        state = workflow.resume()
        self.assertEqual(workflow.resume(), state)
        self.assertEqual(state["step"], "done")
        self.assertTrue(json.loads((data / "progress.json").read_text())["done"])
        self.assertEqual(self.writes, ["commit", "push", "create"])
        self.assert_main_intact()

    def test_routes(self):
        for route, classes in core.CLASSES.items():
            for klass in classes:
                for order in ("code-first", "tests-first"):
                    for forge in ("github", "gitlab"):
                        with self.subTest(route=route, klass=klass, order=order, forge=forge):
                            self.request = False
                            self.trace.clear()
                            self.writes.clear()
                            self.prepare(forge, route, klass, order)
                            self.event(type="published", **self.reconcile())
                            self.event(type="ci", status=publish.poll(self.state),
                                       sha=self.state["pushed_sha"])
                            self.assertEqual(self.state["step"], "done", self.trace)
                            self.assertEqual(self.writes, ["commit", "push", "create"], self.trace)
                            self.assert_main_intact()

    def test_dirty_main_is_detected(self):
        state = dict(workspace.identity(), main_before=workspace.checkout(self.main))
        (self.main / "product").write_text("accidental edit")
        with self.assertRaisesRegex(ValueError, "main_checkout_changed:product"):
            workspace.inspect(state)
        with self.assertRaises(AssertionError):
            self.assert_main_intact()

    def test_missing_approval(self):
        self.prepare()
        del self.state["approvals"]["gate_b"]
        with self.assertRaisesRegex(ValueError, "Gate B"):
            self.reconcile()
        self.assertEqual(self.writes, [])

    def test_change_after_approval(self):
        self.prepare()
        Path("product").write_text("changed")
        with self.assertRaisesRegex(ValueError, "snapshot"):
            self.reconcile()
        self.assertEqual(self.writes, [])

    def test_ci(self):
        self.prepare()
        self.state.update(self.reconcile())
        for forge in ("github", "gitlab"):
            self.state["forge"] = forge
            for status in ("manual", "failed", "canceled", "running", "skipped", "success"):
                self.status = status
                self.assertEqual(publish.poll(self.state), status, self.trace)
            self.sha = "b" * 40
            with self.assertRaisesRegex(ValueError, "head changed"):
                publish.poll(self.state)
            self.sha = None
            with patch.object(publish, "_run", self.execute), patch("subprocess.run", side_effect=OSError("network down")):
                with self.assertRaises(ValueError):
                    publish.poll(self.state)

    def test_followup(self):
        self.prepare()
        prior = self.reconcile()
        self.prepare("github", order="tests-first")
        latest = self.reconcile()
        self.assertEqual(prior["mr_id"], latest["mr_id"])
        self.assertNotEqual(prior["pushed_sha"], latest["pushed_sha"])
        self.assertEqual(self.writes, ["commit", "push", "create", "commit", "push"])

    def crash(self, forge, timing, action):
        self.prepare(forge)
        self.interrupt = (timing, action)
        with self.assertRaises(Crash):
            self.reconcile()
        self.interrupt = None
        self.state = json.loads(self.durable.read_text())
        if timing == "after":
            if action == "create":
                with patch.object(publish, "_api", side_effect=ValueError("API offline")):
                    with self.assertRaisesRegex(ValueError, "API offline"):
                        self.reconcile()
                self.sha = "b" * 40
                with self.assertRaisesRegex(ValueError, "request head mismatch"):
                    self.reconcile()
                self.sha = None
                self.assertEqual(self.state["publication"]["intent"], "request")
            result = self.reconcile()
            self.assertEqual(self.reconcile(), result)
            self.assertEqual(self.writes, ["commit", "push", "create"], self.trace)
        else:
            count = len(self.writes)
            with self.assertRaises(ValueError):
                self.reconcile()
            self.assertEqual(len(self.writes), count, self.trace)
        self.assert_main_intact()


for forge in ("github", "gitlab"):
    for timing in ("before", "after"):
        for action in ("commit", "push", "create"):
            setattr(Flow, f"test_crash_{forge}_{timing}_{action}",
                    lambda self, f=forge, t=timing, a=action: self.crash(f, t, a))
