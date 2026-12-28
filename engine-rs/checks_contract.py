"""Run Python's black-box fixtures against Rust, then compare paired attempts."""
import json
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_fixture import NATIVE, project
from context_contract import PY, RUST, Sandbox, answer
from deliver_engine import store
import test_routes_cli
import test_cli
import test_regression
import test_matrix
import test_local_checks


class Regression(test_regression.Regression):
    def setUp(self):
        super().setUp()
        binary = patch.object(test_regression, "BIN", RUST)
        binary.start()
        self.addCleanup(binary.stop)

    def start(self):
        if NATIVE and "regression" not in self.config:
            self.config.update(project())
        super().start()

    # These methods invoke Python-only utilities directly.
    test_cleanup_respects_active_and_recent = None
    test_timeout_and_start_failure = None


class RustChecks:
    def cmd(self, *args, **kwargs):
        binary = RUST if args[0] in ("run","matrix") or args[:2] in (("event","red"),("event","green")) else PY
        with patch.object(test_cli, "BIN", binary):
            return super().cmd(*args, **kwargs)


class Local(RustChecks, test_local_checks.LocalChecks):
    def start(self, order="code-first", **commands):
        if NATIVE and order == "tests-first" and "local_checks" in commands:
            profile = project()
            for item in commands["local_checks"]:
                if item["id"] == "test" and item["argv"] == [sys.executable, "-B", "test.py"]:
                    item["argv"] = profile["test"]
                    commands["regression"] = profile["regression"]
        return super().start(order, **commands)

    test_init_error_hints = None
    test_incomplete_green_evidence = None


class Matrix(RustChecks, test_matrix.Matrix):
    pass


class MixedRoutes(test_routes_cli.MajorRoutes):
    """Python intake and gates consume evidence from Rust in a linked worktree."""
    def invoke(self, *args, error=None):
        if args[:2] in (("event", "spec_review"), ("event", "red"), ("event", "green")):
            code, result = answer(self, RUST, self.wt, args)
            self.assertEqual(code, 0, result)
            return result
        return super().invoke(*args, error=error)

    def play(self, route, order):
        if not NATIVE or order != "tests-first":
            return super().play(route, order)
        # Native version of MajorRoutes.play. The Python oracle drives gates
        # and verifies the Rust JUnit evidence, including requirement mapping.
        config = self.root / "profile.json"
        config.write_text(json.dumps(dict(
            tests=["test.py"], product=["product"], contracts=["contract.txt"],
            build=[sys.executable, "-c", "compile(open('test.py').read(), 'test.py', 'exec')"],
            expected_failure="expected normalized output", **project())))
        self.view = self.invoke("init", "--route", route, "--class", "major", "--order", order,
                                "--base", "main", "--config", str(config), "--data-class", "fixture")
        product = Path("product")
        if route == "prototype-first":
            original = product.read_text()
            product.write_text("preview")
            self.send("spike")
            self.send("gate_spike")
            product.write_text(original)
        if route == "contract-first":
            Path("contract.txt").write_text("normalize_email(str) -> str")
            self.send("contract")
            self.send("gate_contract")
        spec = Path(".agents/deliver/spec.md")
        spec.write_bytes((test_routes_cli.ROOT / "evals/fixtures/specs/clean-small-feature.md").read_bytes())
        self.send("spec")
        self.assertEqual(set(self.view["reports"]), {"deliver-spec-linter", "deliver-spec-reviewer"})
        self.report("deliver-spec-reviewer")
        self.send("spec_review")
        self.send("gate_a")
        Path("test.py").write_text('from pathlib import Path\nassert Path("product").read_text() == "alice@example.com", "expected normalized output"\n')
        self.send("red")
        mapping = self.invoke("matrix", "--template")
        self.assertEqual(mapping["format"], "junit")
        mapping["requirements"][0]["tests"] = ["test.py"]
        Path(".agents/deliver/matrix.json").write_text(json.dumps(mapping))
        product.write_text("alice@example.com")
        self.send("implement")
        self.send("green")
        self.assertEqual(set(self.view["reports"]), {"deliver-code-reviewer", "deliver-correctness-reviewer"})
        self.report("deliver-correctness-reviewer")
        self.send("review", error="missing_or_invalid_report")
        self.report("deliver-code-reviewer")
        self.send("review")
        proof = self.invoke("evidence")
        self.assertFalse(proof["blockers"])
        self.assertEqual(len(proof["review"]["reviewers"]), 2)
        self.assertEqual(proof["matrix"]["covered"], ["B1"])
        self.assertEqual(proof["red"]["reason"], "expected_failure")
        self.send("gate_b")
        self.assertEqual(self.view["step"], "publish", self.trace)
        self.assertEqual(self.operator.call_count, 2 if route == "spec" else 3)
        self.assert_main_intact()

    def test_spec_tests_first(self):
        self.play("spec", "tests-first")

    def test_prototype_tests_first(self):
        self.play("prototype-first", "tests-first")

    def test_contract_code_first(self):
        self.play("contract-first", "code-first")


class Pair(Sandbox):
    maxDiff = None

    def start(self, test, order="tests-first", **extra):
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        self.data = Path(".agents/deliver")
        self.data.mkdir(parents=True)
        (self.data/"plan.md").write_text("approved")
        config = self.data/"config.json"
        config.write_text(json.dumps(dict(product=["product"], tests=["test.py"], test=test,
                                         expected_failure="broken", notifications=False, **extra)))
        code, result = answer(self, PY, self.wt, ("init", "--host","test","--config",str(config),
                              "--base","main","--route","light","--order",order))
        self.assertEqual(code, 0, result)
        self.flow = result["flow_id"]
        if order=="tests-first":
            Path("test.py").write_text("test")

    def pair(self, kind, error=None, run=False):
        before = store.STATE.read_bytes()
        rev = str(store.load(store.STATE)["revision"])
        args = ("--compact", *(("run",) if run else ("event",kind)),
                "--flow",self.flow,"--rev",rev,"--id",kind+rev)
        folder = self.data/"checks"/self.flow/rev
        def invoke(binary):
            code, result = answer(self,binary,self.wt,args)
            self.assertEqual(code, int(bool(error)),result)
            if error:
                self.assertIn(error,result["reason"])
                self.assertEqual(store.STATE.read_bytes(),before)
            state = store.load(store.STATE)
            state["journal"][-1].pop("at")
            files = {p.relative_to(folder): json.loads(p.read_bytes()) if p.suffix==".json" else p.read_bytes()
                     for p in folder.rglob("*") if p.is_file()}
            return result,state,files
        backup = self.root/"saved"
        if folder.exists():
            shutil.copytree(folder, backup)
        expected = invoke(PY)
        store.STATE.write_bytes(before)
        if folder.exists():
            shutil.rmtree(folder)
        if backup.exists():
            backup.rename(folder)
        actual = invoke(RUST)
        self.assertEqual(expected,actual)
        self.assert_main_intact()
        if not error and kind in ("red","green"):
            self.assertTrue(answer(self,RUST,self.wt,args)[1]["duplicate"])
        return actual[0]

    def test_targeted(self):
        self.start([sys.executable,"-c",'''
import os
from pathlib import Path
red = os.environ["DELIVER_TEST_PHASE"] == "red"
assert os.environ["DELIVER_TEST_ID"] == "target" and os.environ["DELIVER_TEST_PATH"] == "test.py"
ids = ["target", "other"] if not Path(".agents/deliver/drop").exists() else ["target"]
disc = "".join('<test id="%s"/>' % i for i in ids)
failure = '<failure type="AssertionError" message="broken"/>' if red else ''
cases = '<testcase name="target" file="test.py">'+failure+'</testcase>'
if not red and len(ids)>1: cases += '<testcase name="other"/>'
Path(os.environ["DELIVER_TEST_REPORT"]).write_text('<testsuite><discovery>'+disc+'</discovery>'+cases+'</testsuite>')
raise SystemExit(int(red))
'''],regression=dict(format="junit",id="target",path="test.py",targeted=True))
        self.pair("red",run=True)
        Path("product").write_text("fixed")
        self.pair("implement")
        (self.data/"drop").touch()
        self.pair("green","target_not_passed")
        (self.data/"drop").unlink()
        self.assertEqual(self.pair("green",run=True)["step"],"review")

    def test_command_errors(self):
        self.start(["/nonexistent-123"],"code-first")
        self.pair("implement")
        self.pair("tests")
        self.pair("green","command_start_failed")

    def test_timeout(self):
        self.start([sys.executable,"-c","import time;print('partial',flush=True);time.sleep(5)"],
                   "code-first",timeout=1)
        self.pair("implement")
        self.pair("tests")
        self.pair("green","command_timeout")

    def test_native_recheck(self):
        # The Rust subprocess gets only git on PATH. The runner is a POSIX
        # shell builtin fixture, including during replay in a detached clone.
        self.start(["/bin/sh", "-c", """
read -r value < product
if [ "$value" = initial ]; then
  printf '%s' '<testsuite><testcase name="x"><failure type="AssertionError" message="broken"/></testcase></testsuite>' > "$DELIVER_TEST_REPORT"
  exit 1
fi
printf '%s' '<testsuite><testcase name="x"/></testsuite>' > "$DELIVER_TEST_REPORT"
"""],regression=dict(format="junit",id="x",path="test.py"))
        self.pair("red")
        Path("product").write_text("fixed")
        self.pair("implement")
        Path("test.py").write_text("changed")
        self.pair("invalidate")
        result = self.pair("green")
        self.assertIn("recheck", result["last_checks"])
        self.assertEqual(Path("product").read_text(), "fixed")

    def report_fixture(self, fmt, target):
        self.start(["/bin/sh","-c", """
read -r code < .agents/deliver/code
IFS= read -r contents < .agents/deliver/fixture
printf '%s' "$contents" > "$DELIVER_TEST_REPORT"
exit "$code"
"""], regression=dict(format=fmt, id=target, path="test.py"))

    def report(self, text, code=1):
        (self.data/"code").write_text(str(code))
        (self.data/"fixture").write_text(text if isinstance(text,str) else json.dumps(text))

    def test_pytest(self):
        self.report_fixture("pytest","test.py::x")
        case = dict(nodeid="test.py::x",outcome="failed",
                    call=dict(outcome="failed",crash=dict(message="AssertionError: broken")))
        self.report(dict(tests=[dict(case,setup=dict(outcome="failed"))]))
        self.pair("red","expected_failure_missing")
        self.report(dict(tests=[case]))
        self.pair("red")
        Path("product").write_text("fixed")
        self.pair("implement")
        case.update(outcome="passed",call=dict(outcome="passed"))
        self.report(dict(tests=[case,case]),0)
        self.pair("green","target_not_passed")
        self.report(dict(tests=[case]),0)
        self.pair("green")

    def test_jest(self):
        self.report_fixture("jest","x")
        case=dict(fullName="x",status="failed",failureMessages=["broken"],
                  failureDetails=[dict(matcherResult=dict(pass_=False))])
        suite=dict(name="product",assertionResults=[case])
        self.report(dict(testResults=[suite]))
        self.pair("red","expected_failure_missing")
        suite["name"]="test.py"
        self.report(dict(testResults=[suite]))
        self.pair("red")
        Path("product").write_text("fixed")
        self.pair("implement")
        case["status"]="passed"
        self.report(dict(testResults=[suite]),0)
        self.pair("green")

    def test_conflicting_junit(self):
        self.report_fixture("junit","x")
        for text in ['<testsuite>', '<testsuite xmlns="urn:other"><testcase name="x"><failure type="AssertionError" message="broken"/></testcase></testsuite>',
                     '<testsuites failures="0"><testsuite><testcase name="x"><failure type="AssertionError" message="broken"/></testcase></testsuite></testsuites>',
                     '<testsuite><testcase name="x"><failure type="ImportError">AssertionError: broken</failure></testcase></testsuite>']:
            self.report(text)
            self.pair("red","expected_failure_missing")

    def test_inventory_survives_invalidation(self):
        self.start(["/bin/sh","-c", """
read -r id < test.py
printf '<testsuite><discovery><test id="target"/><test id="%s"/></discovery><testcase name="target" file="test.py"><failure type="AssertionError" message="broken"/></testcase></testsuite>' "$id" > "$DELIVER_TEST_REPORT"
exit 1
"""], regression=dict(format="junit", id="target", path="test.py", targeted=True))
        self.pair("red")
        self.pair("invalidate")
        Path("test.py").write_text("replacement")
        self.pair("red","expected_failure_missing")
        Path("test.py").write_text("test")
        self.pair("red")

    def test_run_replay(self):
        self.start(["/bin/sh","-c","echo check >> .agents/deliver/count"],"code-first")
        self.pair("implement")
        self.pair("tests")
        args = ("--flow",self.flow,"--rev","2","--id","same")
        code, result = answer(self, PY, self.wt, ("event","green",*args))
        self.assertEqual(code,0,result)
        before = store.STATE.read_bytes()
        for options in [args, (*args,"--polls","7"), (*args,"--rev","1"), (*args,"--polls","0")]:
            request = ("run",*options)
            self.assertEqual(answer(self,PY,self.wt,request),answer(self,RUST,self.wt,request))
        self.assertEqual((self.data/"count").read_text(),"check\n")
        self.assertEqual(store.STATE.read_bytes(),before)
        inspect = ("run","--flow",self.flow,"--rev","3","--id","inspect")
        self.assertEqual(answer(self,PY,self.wt,inspect),answer(self,RUST,self.wt,inspect))

    def test_coverage_retry(self):
        self.start(["/bin/sh","-c","exit 0"],"code-first",coverage=["/bin/sh","-c","exit 1"])
        self.pair("implement")
        for attempt in range(3):
            self.pair("tests")
            result=self.pair("green",run=True)
            self.assertEqual(result["step"], "tests" if attempt<2 else "blocked")

    def test_baseline_skips(self):
        self.start(["/bin/sh","-c", """
extra='<test id="old"/>'
case='<testcase name="old"><skipped/></testcase>'
if [ "$DELIVER_TEST_PHASE" = red ]; then
  failure='<failure type="AssertionError" message="broken"/>'
  case=''
  code=1
elif [ -f .agents/deliver/new ]; then
  extra="$extra"'<test id="new"/>'
  case="$case"'<testcase name="new"><skipped/></testcase>'
fi
printf '<testsuite><discovery><test id="target"/>%s</discovery><testcase name="target" file="test.py">%s</testcase>%s</testsuite>' "$extra" "$failure" "$case" > "$DELIVER_TEST_REPORT"
exit "${code:-0}"
"""],regression=dict(format="junit",id="target",path="test.py",targeted=True,baseline_skips=["old"]))
        self.pair("red")
        self.pair("implement")
        (self.data/"new").touch()
        self.pair("green","target_not_passed")
        (self.data/"new").unlink()
        self.pair("green")

    def test_output(self):
        self.start(["/bin/sh","-c","printf abc; printf def >&2; exit 1"],"code-first")
        self.pair("implement")
        self.pair("tests")
        self.pair("green",run=True)


if __name__ == "__main__":
    unittest.main()
