"""Differential replay of lint-spec and spec_review against Deliver 2.8."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_fixture import usage
import intake_contract as intake
from context_contract import PY, ROOT, RUST, Sandbox, answer
from deliver_engine import store
from deliver_engine.review_schema import valid_report

FIXTURES = ROOT / "evals/fixtures/specs"
LINTER = "deliver-spec-linter"
REVIEWER = "deliver-spec-reviewer"


def normalize(test, doc):
    test.assertTrue(valid_report(doc), doc)
    test.assertRegex(doc.pop("created_at"), r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
    return doc


class Lint(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def compare(self, *args, out=None):
        def run(cmd, env):
            if out:
                out.unlink(missing_ok=True)
            p = subprocess.run([*cmd, *args], cwd=self.root, env=env, capture_output=True, timeout=15)
            data = out.read_bytes() if out and out.is_file() else p.stdout
            if data.startswith(b"{"):
                data = normalize(self, json.loads(data))
            if len(cmd) == 1:
                if isinstance(data, bytes):
                    data = usage(data, "lint-spec")
                return p.returncode, usage(p.stderr, "lint-spec"), data, p.stdout if out else None
            return p.returncode, p.stderr, data, p.stdout if out else None
        self.assertEqual(run([ROOT/"bin/lint-spec.sh"], os.environ),
                         run([RUST, "lint-spec"], dict(os.environ, PATH="/nonexistent")), args)

    def test_fixtures(self):
        for path in sorted(FIXTURES.glob("*.md")):
            for mode in ("lightweight", "repo-workflow"):
                with self.subTest(path=path, mode=mode):
                    self.compare(path, "--mode", mode, "--root", ".")

    def test_cli(self):
        path = FIXTURES/"clean-config-flag.md"
        for args in [(), ("missing",), (path,"--help"), (path,"--unknown"), (path,"--mode","strict"),
                     (path,"--root"), (path,"--mode"), (path,"--out")]:
            self.compare(*args)
        out = self.root/"reports/lint.json"
        self.compare(path, "--out", out, out=out)
        self.compare(FIXTURES/"defect-bulk-delete.md", "--out", out, out=out)

    def test_structure(self):
        path = self.root/"задача.md"
        text = (FIXTURES/"clean-small-feature.md").read_text()
        for body in ["", "## Behaviour\n```\n## Goal\n```\n## Code impact\nhttps://example.test/a.py",
                     text.replace("## Goal","## Context").replace("## Behaviour","## Goal\n## Behaviour"),
                     "## Behaviour\n- B7 intuitive\n* B8 works\n## Unchanged\nU1 look nice\n"
                     "## Code impact\n`Makefile` `no/such/path`\nTBD ??? TODO TODO <TASK> <state>",
                     text.replace("src/auth/signup.py","new.rs").replace("\n","\r\n")]:
            path.write_text(body)
            self.compare(path.name, "--root", str(self.root))

    def test_safeguards(self):
        path = self.root/"spec.md"
        for statement in ["without batching or a kill switch", "No LIMIT, but use chunks",
                          "No more than 50 in a batch", "not only batching", "No throttling. Use batches",
                          "Batching is explicitly out of scope", "don't throttle", "never use a feature flag",
                          "## Non-goals\nBatching", "batching will be omitted", "neither LIMIT nor batching"]:
            path.write_text("## Behaviour\nDELETE FROM x\n"+statement)
            for mode in ("lightweight","repo-workflow"):
                self.compare(path, "--mode", mode)


class Spec(Sandbox):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.binary = intake.crash_binary()

    def start(self, major=False, specs=None, mode="lightweight"):
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        self.specs = specs or [".agents/deliver/spec.md"]
        cfg = self.root/"config.json"
        cfg.write_text(json.dumps(dict(product=["product"], tests=["test.py"], test=["true"],
                                       specs=self.specs, spec_mode=mode, notifications=False)))
        code, result = answer(self, PY, self.wt, ("init","--config",str(cfg),"--route","spec",
                             "--class","major" if major else "minor","--order","code-first",
                             "--base","main","--host","test"))
        self.assertEqual(code,0,result)
        self.flow = result["flow_id"]
        for path in self.specs:
            Path(path).write_bytes((FIXTURES/"clean-small-feature.md").read_bytes())

    def args(self, kind):
        rev = str(store.load(store.STATE)["revision"])
        return ("event",kind,"--flow",self.flow,"--rev",rev,"--id","s"+rev)

    def submit(self):
        code, self.view = answer(self, RUST, self.wt, self.args("spec"))
        self.assertEqual(code,0,self.view)
        self.lint = Path(self.view["reports"][LINTER])

    def pair(self, expected):
        before = store.STATE.read_bytes()
        args = self.args("spec_review")
        def collect(binary):
            code, result = answer(self, binary, self.wt, args)
            self.assertEqual(code,0,result)
            self.assertEqual(result["step"],expected)
            state = store.load(store.STATE)
            last = state["journal"][-1]
            last.pop("at")
            docs = [json.loads((self.lint if i==0 else self.lint.with_suffix(f".{i}.json")).read_bytes())
                    for i in range(len(self.specs))]
            if REVIEWER in self.view["reports"]:
                docs.append(json.loads(Path(self.view["reports"][REVIEWER]).read_bytes()))
            self.assertEqual(last["evidence"].pop("reports_hash"),store.digest(docs))
            for doc in docs[:len(self.specs)]:
                normalize(self,doc)
            return result,state,docs
        oracle = collect(PY)
        store.STATE.write_bytes(before)
        self.lint.write_text("stale")
        self.assertEqual(collect(RUST),oracle)
        saved = self.lint.read_bytes()
        accepted = store.STATE.read_bytes()
        for binary in (RUST,PY):
            self.assertTrue(answer(self,binary,self.wt,args)[1]["duplicate"])
            self.assertEqual(store.STATE.read_bytes(),accepted)
        self.assertEqual(self.lint.read_bytes(),saved)
        self.assert_main_intact()

    def test_minor(self):
        self.start()
        self.submit()
        self.pair("gate_a")

    def test_major(self):
        self.start(True, ["first.md","second.md"])
        self.submit()
        report = Path(self.view["reports"][REVIEWER])
        before = store.STATE.read_bytes()
        for issue in ("missing","invalid","stale"):
            if issue=="invalid":
                report.write_text("{}")
            if issue=="stale":
                report.write_text(json.dumps(dict(self.view["report_fields"], reviewer=REVIEWER,
                    verdict="NO_OBJECTIONS",issues=[],revision=0)))
            args = self.args("spec_review")
            expected = answer(self,PY,self.wt,args)
            self.assertEqual(expected[0],1)
            self.assertEqual(answer(self,RUST,self.wt,args),expected)
            self.assertEqual(store.STATE.read_bytes(),before)
        report.write_text(json.dumps(dict(self.view["report_fields"],reviewer=REVIEWER,
            verdict="OBJECTIONS",deviations=["password=private"],issues=[dict(id="r1",source=REVIEWER,
            owner="orchestrator",severity="MAJOR",location="first.md",rule="scope",summary="missing",fix="")])))
        self.pair("spec")

    def test_retry_limit(self):
        self.start(specs=["first.md","second.md"],mode="repo-workflow")
        Path("second.md").write_text("TODO")
        for step in ("spec","spec","blocked"):
            self.submit()
            self.pair(step)

    def test_restore_report_directory(self):
        self.start()
        self.submit()
        self.lint.parent.rmdir()
        code, result = answer(self, RUST, self.wt, self.args("spec_review"))
        self.assertEqual(code, 0, result)
        self.assertTrue(valid_report(json.loads(self.lint.read_bytes())))

    def test_interrupted_report(self):
        self.start()
        self.submit()
        before = store.STATE.read_bytes()
        args = self.args("spec_review")
        for point in ["partial", "synced", "renamed"]:
            intake.Recovery.kill(self, self.lint, point, args)
            self.assertEqual(store.STATE.read_bytes(), before)
            self.assertEqual(self.lint.exists(), point=="renamed")
        self.assertTrue(valid_report(json.loads(self.lint.read_bytes())))
        self.pair("gate_a")

    def test_drift_during_lint(self):
        self.start()
        self.submit()
        before = store.STATE.read_bytes()
        intake.edit_before_commit(self, self.args("spec_review"), "changed_during_action",
                                  lambda: Path(self.specs[0]).write_text("TODO"), target=self.lint)
        self.assertEqual(store.STATE.read_bytes(), before)
        self.assertEqual(store.load(store.STATE)["gates"]["gate_a"], "pending")

    def test_secondary_report_symlink(self):
        self.start(specs=["first.md","second.md"])
        self.submit()
        before = store.STATE.read_bytes()
        other = self.root/"untouched"
        other.write_text("untouched")
        second = self.lint.with_suffix(".1.json")
        second.symlink_to(other)
        code, result = answer(self, RUST, self.wt, self.args("spec_review"))
        self.assertEqual(code,1,result)
        self.assertIn("symlink_path",result["reason"])
        self.assertEqual(other.read_text(),"untouched")
        self.assertTrue(second.is_symlink())
        self.assertEqual(store.STATE.read_bytes(),before)
        second.unlink()
        self.pair("gate_a")

    def test_invalid_mode(self):
        self.start(mode="unknown")
        self.submit()
        before = store.STATE.read_bytes()
        self.lint.write_text('{"verdict":"NO_OBJECTIONS"}')
        code, result = answer(self, RUST, self.wt, self.args("spec_review"))
        self.assertEqual((code,result["reason"]),(1,"lint_failed"))
        self.assertEqual(store.STATE.read_bytes(),before)

    def test_invalid_utf8(self):
        self.start()
        Path(self.specs[0]).write_bytes(b"bad\xff")
        self.submit()
        before = store.STATE.read_bytes()
        code, result = answer(self, RUST, self.wt, self.args("spec_review"))
        self.assertEqual((code,result["reason"]),(1,"lint_failed"))
        self.assertEqual(store.STATE.read_bytes(),before)

    def test_drift(self):
        self.start()
        self.submit()
        Path(self.specs[0]).write_text("changed")
        args = self.args("spec_review")
        expected = answer(self,PY,self.wt,args)
        self.assertEqual(expected[0],1)
        self.assertEqual(answer(self,RUST,self.wt,args),expected)


if __name__ == "__main__":
    unittest.main()
