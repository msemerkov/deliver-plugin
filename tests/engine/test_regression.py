"""RED/GREEN verification and durable attempt evidence in real linked worktrees."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from harness import Sandbox
from deliver_engine import checks, regression, store
from deliver_engine.workspace import DATA, ROOT

BIN = ROOT / "bin/deliver-engine"
SCRIPT = 'from pathlib import Path\nassert Path("product").read_text()=="fixed", "broken"\n'


class Targeted(unittest.TestCase):
    def test_skip_policy(self):
        report = (b'<testsuite tests="2" skipped="1"><discovery><test id="target"/><test id="other"/>'
                  b'</discovery><testcase name="target" file="t.py"/><testcase name="other" file="t.py">'
                  b'<skipped/></testcase></testsuite>')
        spec = dict(format="junit", id="target", path="t.py", targeted=True)
        cfg = dict(regression=spec, tests=["t.py"], expected_failure="broken")
        self.assertFalse(regression.verified(cfg, Path.cwd(), report, False))
        spec["baseline_skips"] = ["other"]
        regression.validate(cfg, True)
        self.assertTrue(regression.verified(cfg, Path.cwd(), report, False))
        for bad in ("other", ["target"], [""], [1], ["other", "other"]):
            spec["baseline_skips"] = bad
            with self.assertRaises(ValueError):
                regression.validate(cfg, True)
        del spec["baseline_skips"], spec["targeted"]
        self.assertTrue(regression.verified(cfg, Path.cwd(), report, False))


class Regression(Sandbox):
    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        DATA.mkdir(parents=True)
        (DATA / "plan.md").write_text("confirmed")
        self.config = dict(product=["product"], tests=["test.py"], expected_failure="broken",
                           test=[sys.executable, "-B", "test.py"])

    def start(self):
        cfg = DATA / "config.json"
        cfg.write_text(json.dumps(self.config))
        self.view = json.loads(subprocess.check_output([
            BIN, "init", "--host", "test", "--config", cfg, "--base", "main",
            "--route", "light", "--order", "tests-first"]))
        Path("test.py").write_text(SCRIPT)

    def event(self, kind, error=None):
        s = self.view
        result = subprocess.run([BIN, "--compact", "event", kind, "--flow", s["flow_id"],
                                 "--rev", str(s["revision"]), "--id", kind+str(s["revision"])],
                                capture_output=True, text=True)
        if error:
            self.assertEqual(result.returncode, 1, result)
            reply = json.loads(result.stderr)
            self.assertIn(error, reply["reason"])
            self.assertEqual(store.load(store.STATE)["revision"], s["revision"])
            return reply
        self.assertEqual(result.returncode, 0, result)
        self.view = json.loads(result.stdout)
        return self.view

    def test_import_error_retry_replay(self):
        self.start()
        initial = self.view
        Path("test.py").write_text('import broken_module\nassert False, "broken"')
        failure = self.event("red", "expected_failure_missing")
        Path("test.py").write_text(SCRIPT)
        success = self.event("red")["last_checks"]["test"]
        self.assertNotEqual(failure["log"], success["log"])
        self.assertIn("ModuleNotFoundError", Path(failure["log"]).read_text())
        for log in (failure["log"], success["log"]):
            meta = json.loads(Path(log).with_suffix(".json").read_text())
            self.assertEqual(meta["exit"], 1)
            self.assertEqual(meta["log"], log)
            self.assertEqual(meta["sha256"], hashlib.sha256(Path(log).read_bytes()).hexdigest())
            self.assertTrue(meta["reason"])
        self.view = initial
        self.assertTrue(self.event("red")["duplicate"])
        self.assertEqual(len(list(DATA.rglob("*.log"))), 2)
        attempts = json.loads(subprocess.check_output([BIN, "evidence"]))["attempts"]
        self.assertEqual([a["accepted"] for a in attempts], [False, True])
        self.assertTrue(attempts[0]["rejected"])
        self.assertEqual(attempts[0]["checks"]["test"]["reason"], "expected_failure_missing")

    def test_recover_missing_red_log(self):
        self.start()
        red = self.event("red")
        Path("product").write_text("fixed")
        self.event("implement")
        review = self.event("green")
        for role, name in review["reports"].items():
            Path(name).write_text(json.dumps(dict(review["report_fields"], reviewer=role,
                                                   verdict="NO_OBJECTIONS", issues=[])))
        self.event("review")
        Path(red["last_checks"]["test"]["log"]).unlink()
        self.event("approve", "invalid_red")
        self.event("invalidate")
        self.assertIn("recheck", self.event("green")["last_checks"])

    def test_invalidated_red_uses_original_head(self):
        self.start()
        self.event("red")
        head = store.load(store.STATE)["red_evidence"]["base_head"]
        Path("product").write_text("intermediate")
        retry = self.event("invalidate")
        self.assertEqual(retry["step"], "red")
        self.assertEqual(retry["instructions"]["section"], "RED")
        self.assertIn("expected_failure", retry["instructions"]["required_evidence"])
        Path("test.py").write_text('from pathlib import Path\nassert Path("product").read_text()!="intermediate", "broken"')
        self.event("red", "expected_failure_missing")
        self.assertEqual(Path("product").read_text(), "intermediate")
        Path("test.py").write_text(SCRIPT + "# fixed scenario\n")
        self.event("red")
        proof = store.load(store.STATE)["red_evidence"]
        self.assertEqual(proof["base_head"], head)
        Path("product").write_text("fixed")
        self.event("implement")
        self.assertEqual(self.event("green")["step"], "review")
        self.assert_main_intact()

    def test_changed_test_replays_on_base(self):
        self.start()
        self.event("red")
        Path("product").write_text("fixed")
        self.event("implement")
        Path("test.py").write_text('assert True, "broken"')
        self.event("invalidate")
        self.assertIn("regression_passed", self.view["instructions"]["required_evidence"])
        failure = self.event("green", "expected_failure_missing")
        self.assertIn("recheck", failure["log"])
        current = json.loads(subprocess.check_output([BIN, "--compact", "next"]))
        self.assertEqual(current["step"], "green")
        self.assertNotIn("approve", current["instructions"]["actions"])
        self.assertEqual(Path("product").read_text(), "fixed")
        Path("test.py").write_text(SCRIPT + "# corrected test\n")
        self.event("invalidate")
        self.assertEqual(self.event("green")["step"], "review")
        state = store.load(store.STATE)
        proof = state["red_evidence"]
        self.assertEqual(proof["test_hash"], state["last_checks"]["test"]["test_hash"])
        self.assertIn("recheck", proof["log"])
        self.assertIn("AssertionError", Path(proof["log"]).read_text())
        self.assert_main_intact()

    def test_non_assertions(self):
        self.start()
        for source in ('raise RuntimeError("broken")', 'print("broken"); exit(1)',
                       'assert False, "other"\nassert False, "broken"', 'exit(0)'):
            with self.subTest(source=source):
                Path("test.py").write_text(source)
                self.event("red", "expected_failure_missing")

    def test_drift_rejects_even_valid_assertion(self):
        self.start()
        Path("test.py").write_text('from pathlib import Path\nPath("product").write_text("oops")\n'
                                   'assert False, "broken"')
        self.event("red", "changed_during_action")
        refusal, = DATA.rglob("rejected.json")
        self.assertEqual(json.loads(refusal.read_text())["reason"], "changed_during_action")
        self.assertIn("AssertionError", (refusal.parent / "test.log").read_text())

    def test_build_failure_is_not_test_evidence(self):
        self.config["build"] = [sys.executable, "-c", "raise RuntimeError('broken')"]
        self.start()
        self.event("red")
        Path("product").write_text("fixed")
        self.event("implement")
        reply = json.loads(subprocess.check_output([
            BIN, "--compact", "run", "--id", "build", "--flow", self.view["flow_id"],
            "--rev", str(self.view["revision"])]))
        self.assertEqual(reply["failed_checks"], ["build"])
        self.assertEqual(reply["step"], "implement")
        self.assertEqual(reply["last_checks"]["build"]["reason"], "command_failed")

    def test_old_red_cannot_reach_gate_b(self):
        self.start()
        self.event("red")
        Path("product").write_text("fixed")
        self.event("implement")
        review = self.event("green")
        state = store.load(store.STATE)
        del state["red_evidence"]["test_hash"]
        store.persist(state)
        for role, name in review["reports"].items():
            Path(name).write_text(json.dumps(dict(review["report_fields"], reviewer=role,
                                                   verdict="NO_OBJECTIONS", issues=[])))
        self.event("review", "regression_mismatch")
        self.event("invalidate")
        self.assertIn("recheck", self.event("green")["last_checks"])

    def test_junit_target_must_run(self):
        self.config.update(regression=dict(format="junit", id="Calc.target", path="test.py"),
                           test=[sys.executable, "-c", """
from pathlib import Path
import os
case = Path(".agents/deliver/case").read_text()
if case:
    Path(os.environ["DELIVER_TEST_REPORT"]).write_text('<testsuite>'+case+'</testsuite>')
raise SystemExit(int("failure" in case or "error" in case))
"""])
        self.start()
        report = DATA / "case"
        test = '<testcase classname="Calc" name="target">{}</testcase>'
        failure = '<failure type="AssertionError" message="broken"/>'
        for case in (test.format('<error message="broken"/>'), test.format('<failure>broken</failure>'),
                     test.format(failure).replace("target", "other"), test.format(failure)*2):
            report.write_text(case)
            self.event("red", "expected_failure_missing")
        report.write_text(test.format(failure))
        self.event("red")
        Path("product").write_text("fixed")
        self.event("implement")
        for case in ("", "<properties/>", test.format("<skipped/>"), test.format("").replace("target", "other")):
            report.write_text(case)
            self.event("green", "target_not_passed")
        report.write_text(test.format(""))
        self.assertEqual(self.event("green")["step"], "review")

    def test_cleanup_respects_active_and_recent(self):
        from datetime import datetime, timedelta, timezone
        from deliver_engine import check_logs
        self.start()
        proof = self.event("red")["last_checks"]["test"]
        log = Path(proof["log"])
        future = datetime.now(timezone.utc) + timedelta(days=31)
        self.assertEqual(check_logs.prune(store.load(store.STATE), future)["removed"], 0)
        self.event("abort")
        self.assertEqual(json.loads(subprocess.check_output([BIN, "prune-logs"]))["removed"], 0)
        other = log.parent / "notes"
        other.write_text("keep")
        self.assertTrue(log.exists())
        state = store.load(store.STATE)
        self.assertEqual(check_logs.prune(dict(state, step="done"), future)["removed"], 3)
        self.assertFalse(log.exists())
        self.assertTrue(other.exists())
        self.assertEqual(check_logs.prune(state, future)["removed"], 0)

    def test_timeout_and_start_failure(self):
        self.start()
        state = store.load(store.STATE)
        for error, reason in [(subprocess.TimeoutExpired(["private"], 1, output=b"partial"), "command_timeout"),
                              (FileNotFoundError("private"), "command_start_failed")]:
            with patch.object(checks.subprocess, "run", side_effect=error):
                with self.assertRaisesRegex(ValueError, reason) as exc:
                    checks.commands(state, red=True)
            log = Path(str(exc.exception).split(":", 1)[1])
            meta = json.loads(log.with_suffix(".json").read_text())
            self.assertIsNone(meta["exit"])
            self.assertEqual(meta["reason"], reason)
            self.assertNotIn("private", json.dumps(meta))
            self.assertEqual(meta["sha256"], hashlib.sha256(log.read_bytes()).hexdigest())


class Reports(unittest.TestCase):
    def test_junit_conflicting_evidence(self):
        cfg = dict(expected_failure="broken", regression=dict(format="junit", id="target", path="test.py"))
        def verify(attrs, body, red):
            report = f'<testsuite tests="1" {attrs}><testcase name="target">{body}</testcase></testsuite>'
            return regression.verified(cfg, Path.cwd(), report, red)

        failure = '<failure type="AssertionError" message="broken"/>'
        for attrs, body, red in [
                ('failures="1"', '<failure type="ImportError" message="broken">AssertionError: broken</failure>', True),
                ('failures="1"', '<failure message="ImportError: broken">AssertionError: broken</failure>', True),
                ('failures="1"', "", False), ('skipped="1"', "", False),
                ('failures="0"', failure, True), ('failures="1"', failure + '<skipped/>', True)]:
            with self.subTest(attrs=attrs, body=body):
                self.assertFalse(verify(attrs, body, red))
        self.assertTrue(verify('failures="1"', failure, True))
        self.assertTrue(verify('failures="0"', "", False))
        self.assertTrue(verify('failures="1"', '<failure>AssertionError: broken</failure>', True))
        self.assertTrue(verify('failures="1"', '<failure type="java.lang.AssertionError" message="broken"/>', True))

    def test_pytest_and_jest(self):
        cfg = {"expected_failure": "broken"}
        for fmt in ("pytest", "jest"):
            cfg["regression"] = dict(format=fmt, id="target")
            for outcome, message, wanted in [
                    ("failed", "AssertionError: broken", (True, False)),
                    ("failed", "ImportError: broken", (False, False)),
                    ("failed", "AssertionError: another", (False, False)),
                    ("skipped", "", (False, False)), ("passed", "", (False, True))]:
                with self.subTest(fmt=fmt, outcome=outcome, message=message):
                    if fmt == "pytest":
                        case = dict(nodeid="target", outcome=outcome, call=dict(
                            outcome=outcome, crash=dict(message=message)))
                        doc = dict(tests=[case])
                    else:
                        case = dict(fullName="target", status=outcome, failureMessages=[message])
                        doc = dict(testResults=[dict(name="test.js", assertionResults=[case])])
                    observed = tuple(regression.verified(cfg, Path.cwd(), json.dumps(doc), red)
                                     for red in (True, False))
                    self.assertEqual(observed, wanted)
                    self.assertFalse(regression.verified(cfg, Path.cwd(), b"{}", False))
                    self.assertFalse(regression.verified(cfg, Path.cwd(), b"not-json", True))

    def test_jest_source_required_for_regression(self):
        cfg = dict(expected_failure="broken", regression=dict(format="jest", id="target", path="test.js"))
        for red in (True, False):
            case = dict(fullName="target", status="failed" if red else "passed",
                        failureMessages=["AssertionError: broken"] if red else [])
            for fields in ({}, {"name": ""}, {"name": None}, {"name": "test.js"}):
                report = json.dumps(dict(testResults=[dict(fields, assertionResults=[case])]))
                self.assertEqual(regression.verified(cfg, Path.cwd(), report, red), fields.get("name") == "test.js")

    def test_same_id_from_other_file(self):
        for fmt, report in [
                ("junit", b'<testsuite><testcase name="same" file="other.py"/></testsuite>'),
                ("jest", json.dumps(dict(testResults=[dict(name="other.js", assertionResults=[
                    dict(fullName="same", status="passed")])])))]:
            cfg = dict(expected_failure="broken", regression=dict(format=fmt, id="same", path="test.py"))
            self.assertFalse(regression.verified(cfg, Path.cwd(), report, False))

    def test_invalid_profiles(self):
        cfg = dict(tests=["tests"], test=["make", "test"])
        with self.assertRaisesRegex(ValueError, "regression_report_required"):
            regression.validate(cfg, True)
        for path in ["src/test.py", "tests/../test.py", "tests/other.py"]:
            cfg["regression"] = dict(format="pytest", path=path, id="tests/test.py::target")
            with self.assertRaises(ValueError):
                regression.validate(cfg, True)
