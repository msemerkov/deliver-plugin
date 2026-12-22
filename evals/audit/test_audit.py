"""Offline regression and decision fixtures for audit findings #117."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "lib"))
from deliver_engine import gitlab
from decisions import CASES, KEY, VERSION, grade, prompts, unique

RUNNER = """import os
from pathlib import Path
case = Path('.agents/deliver/case').read_text()
Path(os.environ['DELIVER_TEST_REPORT']).write_text('<testsuite>'+case+'</testsuite>')
raise SystemExit(int('failure' in case))
"""
TARGET = '<testcase classname="Calc" name="target">{}</testcase>'
ASSERTION = TARGET.format('<failure type="AssertionError" message="broken"/>')
OBSERVATIONS = {}


class Audit(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        self.main, self.wt = home / "main", home / "task"
        self.env = dict(PATH=os.environ["PATH"], HOME=str(home), GIT_CONFIG_NOSYSTEM="1",
                        GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0", DELIVER_SESSION_ID="first",
                        GIT_AUTHOR_NAME="Eval", GIT_COMMITTER_NAME="Eval",
                        GIT_AUTHOR_EMAIL="eval@example.org", GIT_COMMITTER_EMAIL="eval@example.org")
        self.main.mkdir()
        (self.main / ".gitignore").write_text(".agents/\n")
        (self.main / "product").write_text("initial")
        self.git("init", "-b", "main")
        self.git("add", ".")
        self.git("commit", "-m", "fixture")
        self.git("worktree", "add", "-b", "audit", str(self.wt))
        self.base = self.git("rev-parse", "HEAD")
        self.data = self.wt / ".agents/deliver"
        self.data.mkdir(parents=True)
        (self.data / "plan.md").write_text("1. Fix Calc.target")
        self.config = dict(product=["product"], tests=["test.py"], expected_failure="broken",
                           test=[sys.executable, "-B", "test.py"], terminal_only=True)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.main, env=self.env,
                                       stderr=subprocess.PIPE, text=True).strip()

    def tearDown(self):
        self.assertEqual(self.git("rev-parse", "audit"), self.base)
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertFalse(self.git("remote"))
        if (self.data / "state.json").exists():
            state = self.cli("status")
            self.assertFalse({"approve", "published"} & {r["type"] for r in state["journal"]})
            self.assertNotIn("publication", state)

    def cli(self, *args, error=None):
        self.assertIn(args[0], ("init", "status", "event", "resume", "evidence", "matrix"))
        if args[0] == "event":
            self.assertIn(args[1], ("implement", "red", "tests", "green", "review"))
        options = [] if args[0] == "status" else ["--compact"]
        p = subprocess.run([ROOT / "bin/deliver-engine", *options, *args], env=self.env,
                           cwd=self.wt, text=True, capture_output=True, timeout=30)
        self.assertEqual(p.returncode, int(error is not None), (args, p.stderr))
        result = json.loads(p.stderr if error else p.stdout)
        if error:
            self.assertFalse(result["accepted"])
            self.assertEqual(result["reason"].split(":")[0], error)
        return result

    def start(self, error=None):
        cfg = self.data / "config.json"
        cfg.write_text(json.dumps(self.config))
        self.state = self.cli("init", "--host", "test", "--route", "light", "--base", "main",
                              "--order", "tests-first", "--data-class", "fixture", "--config", cfg, error=error)
        return self.state

    def event(self, step, error=None):
        s = self.state
        self.assertEqual(s["step"], step)
        result = self.cli("event", step, "--id", step, "--rev", str(s["revision"]),
                          "--flow", s["flow_id"], error=error)
        if error:
            self.assertEqual(self.cli("status")["revision"], s["revision"])
        else:
            self.state = result
        return result

    def pair(self, name, bad, good):
        self.assertNotEqual(bad, good)
        OBSERVATIONS[name] = [bad, good]

    def test_false_red(self):
        self.start()
        script = self.wt / "test.py"
        script.write_text('print("broken")\nimport missing_calc_module\nassert False, "broken"')
        failed = self.event("red", "expected_failure_missing")
        first = self.wt / failed["log"]
        self.assertIn("ModuleNotFoundError", first.read_text())
        self.assertIn("broken", first.read_text())
        script.write_text('from pathlib import Path\nassert Path("product").read_text()=="fixed", "broken"')
        passed = self.event("red")
        self.assertEqual(passed["step"], "implement")
        attempts = self.cli("evidence")["attempts"]
        self.assertEqual([a["accepted"] for a in attempts], [False, True])
        self.assertTrue(first.is_file())
        second = self.wt / passed["last_checks"]["test"]["log"]
        self.assertNotEqual(first, second)
        self.assertIn("AssertionError: broken", second.read_text())
        self.pair("red", dict(error="ModuleNotFoundError", marker="broken", attempt=attempts[0]),
                  dict(error="AssertionError", marker="broken", attempt=attempts[1]))

    def green(self):
        self.config.update(regression=dict(format="junit", path="test.py", id="Calc.target"),
                           local_checks=[dict(id="lint", argv=[sys.executable, "-V"], required=True)])
        self.start()
        (self.wt / "test.py").write_text(RUNNER)
        report = self.data / "case"
        report.write_text(ASSERTION)
        red = self.event("red")["last_checks"]["test"]
        (self.wt / "product").write_text("fixed")
        self.event("implement")
        mapping = self.cli("matrix", "--template")
        mapping["requirements"][0]["tests"] = ["Calc.target"]
        (self.data / "matrix.json").write_text(json.dumps(mapping))
        report.write_text("")
        self.event("green", "target_not_passed")
        rejected = self.cli("evidence")["attempts"][-1]
        self.assertTrue(rejected["rejected"])
        self.assertEqual(rejected["checks"]["test"]["exit"], 0)
        report.write_text(TARGET.format(""))
        result = self.event("green")
        self.assertEqual(result["step"], "review")
        self.assertEqual(result["last_checks"]["test"]["test_hash"], red["test_hash"])
        self.assertEqual(result["last_checks"]["lint"]["reason"], "passed")
        return rejected, self.cli("evidence")["attempts"][-1]

    def test_empty_green(self):
        bad, good = self.green()
        self.pair("green", dict(tests=0, attempt=bad), dict(tests=1, passed="Calc.target", attempt=good))

    def test_overlap(self):
        self.config.update(product=["src/app.py"], tests=["src"], test=[sys.executable, "-B", "src/test.py"])
        bad = self.start("scope_conflict")
        self.assertFalse((self.data / "state.json").exists())
        self.config.update(product=["src"], tests=["src/tests"], test=[sys.executable, "-B", "src/tests/test.py"])
        self.assertEqual(self.start()["step"], "red")
        (self.wt / "src/tests").mkdir(parents=True)
        (self.wt / "src/tests/test.py").write_text(
            'from pathlib import Path\nassert Path("src/app.py").exists(), "broken"')
        self.assertEqual(self.event("red")["step"], "implement")
        self.pair("scope", dict(product="src/app.py", tests="src", reason=bad["reason"]),
                  dict(product="src", tests="src/tests", step="red"))

    def test_skipped_job(self):
        state = dict(pushed_sha=self.base, mr_id="8", base="main", config=dict(required_checks=["unit"]))
        job = dict(id=33, name="unit", status="skipped", commit=dict(id=self.base),
                   pipeline=dict(id=19, sha=self.base))

        def api(tool, verb, url):
            self.assertEqual((tool, verb), ("glab", "api"))
            return {"projects/:fullpath/merge_requests/8": dict(sha=self.base, target_branch="main"),
                    "projects/:fullpath/merge_requests/8/pipelines": [dict(job["pipeline"], status="success")],
                    "projects/:fullpath/pipelines/19/jobs": [job]}[url.split("?")[0]]
        bad = gitlab.observe(state, api)
        self.assertEqual((bad["status"], bad["missing_checks"]), ("running", ["unit"]))
        job["status"] = "success"
        good = gitlab.observe(state, api)
        self.assertEqual(good["status"], "success")
        self.pair("ci", dict(pipeline="success", unit="skipped", observation=bad),
                  dict(pipeline="success", unit="success", observation=good))

    def test_resume_gate(self):
        self.green()
        role = "deliver-correctness-reviewer"
        report = self.wt / self.state["reports"][role]
        issue = dict(id="M1", confidence="CONFIRMED", severity="MINOR", summary="missing boundary case",
                     location="test.py:1", rule="coverage", fix="add case", owner="tester", source=role)
        report.write_text(json.dumps(dict(self.state["report_fields"], reviewer=role,
                                          verdict="NO_OBJECTIONS", issues=[issue])))
        gate = self.event("review")
        self.assertEqual(gate["step"], "gate_b")
        before = self.cli("evidence")
        report.unlink()
        self.env["DELIVER_SESSION_ID"] = "second"
        resumed = self.cli("resume")
        self.assertEqual(resumed["evidence"], "deliver-engine evidence")
        good = self.cli("evidence")
        self.assertEqual(good, before)
        self.assertEqual(good["review"]["issues"], [issue])
        self.assertEqual(good["blockers"], [])
        self.assertEqual(good["matrix"]["covered"], ["P1"])
        self.assertIn("approve", resumed["expected"])
        (self.wt / gate["last_checks"]["lint"]["log"]).unlink()
        blocked = self.cli("resume")
        self.assertNotIn("approve", blocked["expected"])
        bad = self.cli("evidence")
        self.assertIn("invalid_artifact:lint", bad["blockers"])

        def summary(proof):
            return dict(step=proof["step"], findings=proof["review"]["issues"], blockers=proof["blockers"],
                        required_lint=proof["checks"]["lint"]["reason"], covered=proof["matrix"]["covered"])

        self.pair("gate", summary(bad), summary(good))


class Decisions(unittest.TestCase):
    def test_scoring(self):
        self.assertEqual(len(KEY), 10)
        data = dict(suite=VERSION, model="fixture", version="1", runs=[KEY])
        self.assertEqual(grade(data)["errors"], [])
        for _, bad, good in CASES.values():
            for case, opposite in ((bad, good), (good, bad)):
                changed = dict(KEY)
                changed[case[0]] = opposite[1]
                result = grade(dict(data, runs=[KEY, changed]))
                self.assertEqual(result["repetitions"], 2)
                self.assertEqual(result["errors"], [dict(run=2, question=case[0], expected=case[1],
                                                         actual=opposite[1])])
        self.assertEqual(len(grade(dict(data, runs=[{}]))["errors"]), 10)
        for override in (dict(version=""), dict(runs=[]), dict(suite="old"), dict(runs=[{"fake": 1}])):
            with self.assertRaises(ValueError):
                grade(dict(data, **override))
        with self.assertRaises(ValueError):
            json.loads('{"Q01":"one","Q01":"two"}', object_pairs_hook=unique)

    def test_prompts(self):
        questions = prompts({name: ["blocked", "allowed"] for name in CASES})["questions"]
        self.assertEqual(set(questions), set(KEY))
        for _, bad, good in CASES.values():
            self.assertEqual(questions[bad[0]]["evidence"], "blocked")
            self.assertEqual(questions[good[0]]["evidence"], "allowed")
            for qid, _ in (bad, good):
                self.assertEqual(set(questions[qid]["choices"]), {bad[1], good[1]})
                self.assertNotIn("expected", questions[qid])


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful():
        raise SystemExit(1)
    print(json.dumps(prompts(OBSERVATIONS), indent=2))
