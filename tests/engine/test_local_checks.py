"""Named GREEN checks through the enforcing CLI in a linked worktree."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import unittest

from harness import Sandbox
import test_cli
import test_schema
from deliver_engine import check_logs, core, store
from deliver_engine.workspace import config_check


def command(name, code=0):
    return [sys.executable, "-c",
            f"open('.agents/deliver/trace', 'a').write('{name}\\n'); raise SystemExit({code})"]


def check(name, code=0, required=True):
    return dict(id=name, argv=command(name, code), required=required)


class Profiles(unittest.TestCase):
    def test_bad_settings(self):
        for extra, reason in [
            (dict(lint=["true"]), "local_checks"),
            (dict(typecheck=["true"]), "local_checks"),
            (dict(local_check=[]), "local_checks"),
            (dict(local_checks={}), "invalid_local_checks"),
            (dict(local_checks=[check("lint"), check("lint", 1)]), "duplicate"),
            (dict(local_checks=[check("test")]), "duplicate"),
            (dict(local_checks=[check("rejected")]), "invalid"),
            (dict(local_checks=[check("recheck")]), "invalid"),
            (dict(local_checks=[check("../bad")]), "invalid"),
            (dict(local_checks=[dict(check("lint"), skip=True)]), "invalid"),
            (dict(local_checks=[dict(check("lint"), required=1)]), "invalid"),
            (dict(local_checks=[dict(check("lint"), argv=[])]), "invalid"),
            (dict(local_checks=[dict(check("lint"), argv="true")]), "invalid"),
            (dict(local_checks=[dict(id="lint", argv=["true"])]), "invalid"),
        ]:
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, reason):
                config_check(dict(product=["product"], tests=["test.py"], test=["true"], **extra))


class LocalChecks(Sandbox):
    cmd = test_cli.CommandTests.cmd
    args = test_cli.CommandTests.args
    reports = test_cli.CommandTests.reports

    def setUp(self):
        super().setUp()
        self.data = self.wt / ".agents/deliver"
        self.data.mkdir(parents=True)
        self.trace_file = self.data / "trace"
        (self.data / "plan.md").write_text("approved")

    def start(self, order="code-first", **commands):
        config = self.data / "config.json"
        config.write_text(json.dumps(dict(product=["product"], tests=["test.py"], **commands)))
        return self.cmd("init", "--compact", "--route", "light", "--base", "main",
                        "--host", "test", "--config", config, "--order", order)

    def green(self, s):
        (self.wt / "product").write_text("fixed")
        s = self.cmd(*self.args(s))
        if s["step"] == "tests":
            (self.wt / "test.py").write_text("pass")
            s = self.cmd(*self.args(s))
        self.assertEqual(s["step"], "green")
        guide = s["instructions"]
        self.assertEqual(guide["section"], "GREEN")
        self.assertEqual(guide["required_roles"], ["engine"])
        self.assertIn("required_checks_passed", guide["required_evidence"])
        return s

    def test_ci_is_advisory(self):
        workflow = self.wt / ".github/workflows/test.yml"
        workflow.parent.mkdir(parents=True)
        workflow.write_text("jobs:\n  test:\n    steps:\n      - run: sh lint.sh\n      - run: sh other.sh\n")
        (self.wt / "lint.sh").write_text("echo lint >> .agents/deliver/trace")
        (self.wt / "other.sh").write_text("touch .agents/deliver/unconfirmed")
        self.git("add", ".")
        self.git("commit", "-m", "workflow")
        lint = dict(id="lint", argv=["sh", "lint.sh"], required=True)
        s = self.start(test=command("test"), local_checks=[lint])
        self.assertEqual(self.cmd("analyze")["missing_local"], ["sh other.sh"])
        self.assertFalse(self.trace_file.exists())
        self.cmd(*self.args(self.green(s)))
        self.assertEqual(self.trace_file.read_text().splitlines(), ["test", "lint"])
        self.assertFalse((self.data / "unconfirmed").exists())

    def test_init_error_hints(self):
        cfg = self.data / "config.json"
        for extra, message in [(',"lint":["true"]', "local_checks"),
                               (',"test":["false"]', "duplicate_config_key:test")]:
            cfg.write_text('{"product":["product"],"tests":["test.py"],"test":["true"]' + extra + '}')
            self.cmd("init", "--route", "light", "--base", "main", "--config", cfg, error=message)
            self.assertFalse((self.data / "state.json").exists())

    def test_cleanup_only_configured_checks(self):
        s = self.start(test=command("test"), local_checks=[check("style-1")])
        result = self.cmd(*self.args(self.green(s)))
        log = self.wt / result["last_checks"]["style-1"]["log"]
        other = log.with_name("notes.json")
        other.write_text("keep")
        self.cmd(*self.args(result, "abort"))
        state = self.cmd("status")
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        check_logs.prune(state, datetime.now(timezone.utc) + timedelta(days=31))
        self.assertFalse(log.exists())
        self.assertTrue(other.exists())

    def test_legacy_plan_and_replay(self):
        names = ["build", "test", "coverage"]
        s = self.start(**{k: command(k) for k in names})
        self.assertEqual(s["local_checks"], [check(k) for k in names])
        args = self.args(self.green(s))
        self.assertEqual(self.cmd(*args)["step"], "review")
        self.assertTrue(self.cmd(*args)["duplicate"])
        self.assertEqual(self.trace_file.read_text().splitlines(), names)

    def test_required_failure(self):
        s = self.start(test=command("test"), local_checks=[check("lint", 1), check("typecheck")])
        result = self.cmd("run", "--compact", *self.args(self.green(s))[2:])
        self.assertEqual(result["step"], "implement")
        self.assertEqual(result["instructions"]["section"], "Implementation")
        self.assertNotIn("approve", result["instructions"]["actions"])
        self.assertEqual(result["failed_checks"], ["lint"])
        self.assertEqual(self.trace_file.read_text().splitlines(), ["test", "lint"])

    def test_required_skip(self):
        s = self.start(test=command("test"), local_checks=[check("typecheck", 77)])
        result = self.cmd(*self.args(self.green(s)))
        self.assertEqual(result["step"], "implement")
        self.assertEqual(result["last_checks"]["typecheck"]["reason"], "skipped")

    def test_optional_failures_and_gate_evidence(self):
        items = [check("lint", 1, False), dict(check("audit"), required=False, argv=["missing-112"]),
                 check("typecheck")]
        s = self.start(test=command("test"), local_checks=items)
        self.assertEqual(s["local_checks"], [check("test"), *items])
        s = self.green(s)
        result = self.cmd("run", "--compact", *self.args(s)[2:])
        self.assertEqual(result["step"], "review")
        self.assertNotIn("failed_checks", result)
        self.assertEqual(result["optional_failures"], ["lint", "audit"])
        records = result["last_checks"]
        self.assertFalse(records["lint"]["required"])
        self.assertEqual(records["audit"]["reason"], "command_start_failed")
        self.assertTrue((self.wt / records["audit"]["log"]).exists())
        self.assertEqual(self.trace_file.read_text().splitlines(), ["test", "lint", "typecheck"])
        self.reports(result)
        gate = self.cmd(*self.args(result))
        self.assertEqual(gate["step"], "gate_b")
        resumed = self.cmd("resume")
        self.assertEqual(resumed["last_checks"], records)
        proof = self.cmd("evidence")
        self.assertEqual(proof["optional_failures"], ["lint", "audit"])
        self.assertFalse(proof["blockers"])
        (self.wt / records["typecheck"]["log"]).unlink()
        self.assertIn("invalid_artifact:typecheck", self.cmd("evidence")["blockers"])
        self.assertEqual(resumed["optional_failures"], result["optional_failures"])
        self.assert_main_intact()

    def test_incomplete_green_evidence(self):
        s = self.start(test=command("test"), local_checks=[check("lint"), check("typecheck")])
        self.green(s)
        state = self.cmd("status")
        event = dict(type="green", passed=True, base=state["diff_base"],
                     snapshot=state["snapshot"], spec_hash=state["spec_hash"],
                     checks={key: dict(exit=0, reason="passed") for key in ("test", "lint", "typecheck")})
        for name in ("lint", "typecheck"):
            for bad in (None, dict(exit=0, reason="skipped"), dict(exit=1, reason="command_failed")):
                candidate = deepcopy(event)
                if bad is None:
                    del candidate["checks"][name]
                else:
                    candidate["checks"][name] = bad
                with self.subTest(name=name, bad=bad), self.assertRaisesRegex(ValueError, name):
                    core.apply(state, candidate)

    def test_optional_timeout(self):
        slow = dict(id="audit", argv=[sys.executable, "-c", "import time; time.sleep(5)"], required=False)
        s = self.start(test=command("test"), local_checks=[slow, check("lint")], timeout=1)
        result = self.cmd(*self.args(self.green(s)))
        self.assertEqual(result["step"], "review")
        self.assertEqual(result["optional_failures"], ["audit"])
        self.assertEqual(result["last_checks"]["audit"]["reason"], "command_timeout")
        self.assertEqual(result["last_checks"]["lint"]["exit"], 0)

    def test_old_state_cannot_execute_ignored_command(self):
        s = self.green(self.start(test=command("test")))
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        state = store.load(store.STATE)
        del state["local_checks"]
        state["config"]["local_checks"] = [check("lint")]
        store.persist(state)
        self.cmd(*self.args(s), error="unconfirmed_local_checks")
        self.assertFalse(self.trace_file.exists())
        del state["config"]["local_checks"]
        store.persist(state)
        self.assertEqual(self.cmd(*self.args(s))["step"], "review")
        self.assertEqual(self.trace_file.read_text().splitlines(), ["test"])

    def test_missing_lint_at_review(self):
        s = self.green(self.start(test=command("test"), local_checks=[check("lint")]))
        review = self.cmd(*self.args(s))
        self.reports(review)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        state = store.load(store.STATE)
        del state["last_checks"]["lint"]
        store.persist(state)
        self.cmd(*self.args(review), error="required_local_check_not_passed:lint")
        self.assertEqual(self.cmd(*self.args(review, "invalidate"))["step"], "green")

    def test_named_test_only_red(self):
        test = dict(id="test", argv=[sys.executable, "-B", "test.py"], required=True)
        s = self.start("tests-first", expected_failure="broken", local_checks=[check("lint"), test])
        (self.wt / "test.py").write_text('from pathlib import Path\nassert Path("product").read_text()=="fixed", "broken"')
        s = self.cmd(*self.args(s))
        self.assertFalse(self.trace_file.exists())
        if test_schema.VALIDATOR:
            test_schema.VALIDATOR.validate(json.loads((self.data / "state.json").read_text()))
        result = self.cmd(*self.args(self.green(s)))
        self.assertEqual(result["step"], "review")
        self.assertEqual(self.trace_file.read_text().splitlines(), ["lint"])
        self.assertEqual(result["last_checks"]["test"]["test_hash"], s["last_checks"]["test"]["test_hash"])

    def test_drift_between_checks(self):
        def step(name, code, required=True):
            return dict(id=name, required=required, argv=[sys.executable, "-c",
                        'from pathlib import Path; p=Path("product"); ' + code])

        plan = [step("prepare", 'p.write_text("temp")'),
                step("test", 'assert p.read_text()=="temp"'),
                step("cleanup", 'p.write_text("fixed")')]
        s = self.green(self.start(local_checks=plan))
        self.cmd(*self.args(s), error="changed_during_action")
        self.assertEqual(self.cmd("next")["revision"], s["revision"])
        self.assertEqual((self.wt / "product").read_text(), "temp")
        self.assertEqual(list(self.cmd("evidence")["attempts"][0]["checks"]), ["prepare"])

    def test_optional_drift_between_checks(self):
        plan = [dict(id="format", required=False, argv=[sys.executable, "-c",
                'open(".agents/deliver/plan.md","w").write("changed"); raise SystemExit(1)']),
                dict(id="test", required=True, argv=[sys.executable, "-c",
                'open(".agents/deliver/plan.md","w").write("approved")'])]
        s = self.green(self.start(local_checks=plan))
        self.cmd(*self.args(s), error="changed_during_action")
        self.assertEqual((self.data / "plan.md").read_text(), "changed")
