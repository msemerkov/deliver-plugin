"""Cross-runtime event replay, journal integrity and interrupted writes."""
import hashlib
import json
import os
from pathlib import Path
import pty
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import intake_contract as intake
from context_contract import PY, ROOT, RUST, Sandbox, answer
from deliver_engine import decisions, measurement, store


class Events(Sandbox):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.binary = intake.crash_binary()

    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        self.data = Path(".agents/deliver")
        self.data.mkdir(parents=True)
        (self.data / "plan.md").write_text("approved")
        self.path = store.STATE
        self.prefix = ()

    def start(self, route="light", shadow=False, order="code-first", **extra):
        config = self.data / "config.json"
        config.write_text(json.dumps(dict(product=["product"], tests=["test.py"], test=["true"],
            notifications=False, contracts=["api"], expected_failure="fail", **extra)))
        if shadow:
            self.path = store.SHADOW
            self.prefix = ("--shadow",)
        code, result = answer(self, PY, self.wt, (*self.prefix, "init", "--config", str(config),
            "--base", "main", "--route", route, "--class", "patch" if route=="light" else "major",
            "--host", "test", "--order", order))
        self.assertEqual(code, 0, result)
        self.flow = result["flow_id"]
        self.metric = self.main / ".git/deliver-metrics" / (hashlib.sha256(self.flow.encode()).hexdigest()+".json")

    def args(self, kind, event_id=None, observed=None):
        rev = store.load(self.path)["revision"]
        args = (*self.prefix, "event", kind, "--flow", self.flow, "--rev", str(rev),
                "--id", event_id or str(rev))
        return args if observed is None else (*args, "--observed", json.dumps(observed))

    def pair(self, args, error=None):
        raw = self.path.read_bytes()
        before = store.load(self.path)
        expected = answer(self, PY, self.wt, args)
        oracle = store.load(self.path)
        self.path.write_bytes(raw)
        actual = answer(self, RUST, self.wt, args)
        # These sequential reads may cross a wall-clock second. Preserve
        # exact comparison of pauses, limits, events and all other fields.
        if "task_budget" in expected[1] and "task_budget" in actual[1]:
            py = expected[1]["task_budget"]["used"]
            rs = actual[1]["task_budget"]["used"]
            self.assertIn(rs["seconds"] - py["seconds"], (0, 1))
            rs["seconds"] = py["seconds"]
        self.assertEqual(expected, actual, args)
        self.assertEqual(actual[0], int(bool(error)), actual)
        if error:
            self.assertIn(error, actual[1]["reason"])
        current = store.load(self.path)
        self.assertEqual(before["journal"], current["journal"][:len(before["journal"])])
        if error or actual[1].get("duplicate"):
            self.assertEqual(raw, self.path.read_bytes())
        else:
            self.assertEqual(current["revision"], before["revision"]+1)
            self.assertEqual(json.loads(self.metric.read_bytes()), measurement.project(current))
            if not self.prefix:
                self.assertEqual(json.loads((self.data/"progress.json").read_bytes()), store.progress(current))
            oracle["journal"][-1]["at"] = current["journal"][-1]["at"]
            self.assertEqual(oracle, current)
        self.assert_main_intact()
        return actual[1]

    def test_journal(self):
        self.start()
        Path("product").write_text("change")
        first = self.args("implement")
        self.pair(first)
        self.pair((*first,"--compact"))
        self.pair((*first,"--mr-id","44"), "conflicting_event_id")
        self.pair((*first[:-1],"fresh"),"stale_revision")
        self.pair(self.args("tests","../x"),"invalid_flow_or_event_id")
        self.pair(self.args("tests",observed={}),"observation_in_enforce")
        Path("test.py").touch()
        self.pair(self.args("tests"))
        self.pair(first)
        self.pair(self.args("abort"))
        self.pair(self.args("abort"),"unexpected_event")

    def test_scope_and_invalidations(self):
        self.start()
        Path("test.py").touch()
        self.pair(self.args("implement"),"outside_scope")
        Path("test.py").unlink()
        self.pair(self.args("implement"))
        self.pair(self.args("invalidate"))
        (self.data/"plan.md").write_text("changed")
        self.pair(self.args("invalidate"),"new_intake_required")

    def test_contract(self):
        self.start("contract-first")
        self.pair(self.args("contract"),"missing_contract")
        Path("api").write_text("v1")
        self.pair(self.args("contract"))
        self.pair(self.args("approve"),"operator_terminal_required")
        self.pair(self.args("invalidate"))

    def test_spec(self):
        self.start("spec")
        self.pair(self.args("spec"),"missing_spec")
        (self.data/"spec.md").write_text("draft")
        self.pair(self.args("spec"))
        self.pair(self.args("invalidate"))

    def test_shadow(self):
        self.start(shadow=True,order="tests-first")
        self.pair(self.args("red",observed={}),"red_required")
        self.pair(self.args("red",observed=dict(expected_failure=True,next_step="green")))
        self.pair(self.args("implement"))
        self.pair(self.args("green",observed=dict(passed=True)))
        self.pair(self.args("review",observed=dict(reviewers=["deliver-correctness-reviewer"],verdict="NO_OBJECTIONS")))
        self.pair(self.args("approve"))
        sha = "a"*40
        self.pair(self.args("published",observed=dict(mr_id="1",pushed_sha=sha)))
        self.pair(self.args("ci",observed=dict(sha=sha,status="success")))
        self.assertFalse(store.STATE.exists())
        self.assertFalse((self.data/"progress.json").exists())


    def test_shadow_limits(self):
        self.start(shadow=True)
        self.pair(self.args("implement"))
        self.pair(self.args("tests"))
        for i in range(3):
            view = self.pair(self.args("green",observed={"passed":False,"owner":"tester"}))
            if i < 2:
                self.pair(self.args("tests"))
        self.assertEqual(view["step"],"blocked")
        self.pair(self.args("abort"))

    def test_shadow_spec(self):
        self.start("spec",shadow=True)
        self.pair(self.args("spec"))
        self.pair(self.args("spec_review",observed={}),"reviewer_missing")
        roles = ["deliver-spec-linter", "deliver-spec-reviewer"]
        self.pair(self.args("spec_review",observed=dict(reviewers=roles,verdict="NO_OBJECTIONS")))
        self.pair(self.args("approve"))
        self.pair(self.args("implement"))
        self.pair(self.args("tests"))
        self.pair(self.args("invalidate"))

    def terminal(self, kind, wrong=False):
        args = self.args(kind)
        initial = self.path.read_bytes()
        reply = "no" if wrong else kind+" "+decisions.token(store.load(self.path))
        def send(binary):
            master, slave = pty.openpty()
            try:
                with subprocess.Popen([binary,*args],stdin=slave,stderr=slave,stdout=subprocess.PIPE) as p:
                    os.write(master, (reply+"\n").encode())
                    out = p.communicate(timeout=10)[0]
                    self.assertEqual(p.returncode, int(wrong), out)
                    if wrong:
                        self.assertEqual(self.path.read_bytes(), initial)
                        return
                    state = store.load(self.path)
                    state["journal"][-1].pop("at")
                    return json.loads(out),state
            finally:
                os.close(master)
                os.close(slave)
        oracle = send(PY)
        self.path.write_bytes(initial)
        self.assertEqual(send(RUST),oracle)
        if not wrong:
            self.assertTrue(self.pair(args)["duplicate"])

    def test_operator(self):
        self.start("prototype-first")
        Path("product").write_text("draft")
        self.pair(self.args("spike"))
        self.terminal("approve",wrong=True)
        self.terminal("reject")
        self.pair(self.args("spike"))
        self.terminal("approve")
        (self.data/"spec.md").write_text("draft")
        self.pair(self.args("spec"),"outside_scope")
        Path("product").write_text("initial")
        self.pair(self.args("spec"))

    def test_main_drift(self):
        self.start()
        (self.main/"product").write_text("drift")
        self.baseline = self.files(self.main)
        self.pair(self.args("implement"),"main_checkout_changed")
        self.pair(self.args("abort"))

    def test_budget(self):
        self.start(task_budget={"tokens":100})
        self.pair(self.args("implement"),"task_budget_paused")
        self.pair(self.args("abort"))

    def test_review(self):
        self.start()
        Path("product").write_text("change")
        self.pair(self.args("implement"))
        Path("test.py").touch()
        self.pair(self.args("tests"))
        code, view = answer(self, PY, self.wt, self.args("green"))
        self.assertEqual(code,0,view)
        self.pair(self.args("review"),"missing_or_invalid_report")
        role, path = next(iter(view["reports"].items()))
        report = dict(view["report_fields"], reviewer=role, verdict="NO_OBJECTIONS",issues=[])
        Path(path).write_text(json.dumps(dict(report,revision=0)))
        self.pair(self.args("review"),"stale_report")
        Path(path).write_text(json.dumps(report))
        self.assertEqual(self.pair(self.args("review"))["step"],"gate_b")
        self.pair(self.args("approve"),"operator_terminal_required")
        self.terminal("approve")

    def test_review_revalidates_after_stop(self):
        self.start()
        Path("product").write_text("change")
        self.pair(self.args("implement"))
        Path("test.py").touch()
        self.pair(self.args("tests"))
        code, view = answer(self, PY, self.wt, self.args("green"))
        self.assertEqual(code, 0, view)
        role, name = next(iter(view["reports"].items()))
        path = Path(name)
        report = dict(view["report_fields"], reviewer=role, verdict="NO_OBJECTIONS", issues=[])
        path.write_text(json.dumps(report))
        event = dict(agent_type=role, cwd=str(self.wt), last_assistant_message=name)
        def stop(active):
            return subprocess.run([RUST, "subagent-stop"], capture_output=True, timeout=5,
                                  input=json.dumps(dict(event, stop_hook_active=active)), text=True)
        self.assertEqual(stop(False).returncode, 0)
        # Replacing a previously accepted file must not unlock Gate B.
        for bad in ("{", json.dumps(dict(report, verdict="OBJECTIONS")),
                    json.dumps(dict(report, issues=[dict(id="incomplete")]))):
            path.write_text(bad)
            self.assertEqual(stop(False).returncode, 2)
            self.assertFalse(json.loads(stop(True).stdout)["continue"])
            self.pair(self.args("review"), "missing_or_invalid_report")
        before = self.path.read_bytes()
        path.write_text('{"issues":[false],' + json.dumps(report)[1:])
        self.assertEqual(stop(False).returncode, 2)
        code, result = answer(self, RUST, self.wt, self.args("review"))
        self.assertEqual(code, 1)
        self.assertIn("missing_or_invalid_report", result["reason"])
        self.assertEqual(before, self.path.read_bytes())
        path.write_text(json.dumps(dict(report, snapshot="0" * 64)))
        self.assertEqual(stop(True).stdout, "")
        self.pair(self.args("review"), "stale_report")
        path.write_text(json.dumps(report))
        self.assertEqual(self.pair(self.args("review"))["step"], "gate_b")

    def test_fix_ci(self):
        self.start()
        s = store.load(self.path)
        s.update(step="ci", pushed_sha="a"*40, mr_id="1", ci_status="failed",
                 failure_kind="flaky", publication={"intent":{"id":"x"}})
        s["journal"][-1]["next_step"]="ci"
        store.persist(s)
        self.pair(self.args("abort"),"publication_requires_reconciliation")
        self.pair(self.args("fix_ci"))
        self.pair(self.args("implement"))

    def test_race(self):
        self.start()
        args = self.args("implement")
        with subprocess.Popen([RUST,*args],stdout=subprocess.PIPE,stderr=subprocess.PIPE) as p:
            code, other = answer(self,PY,self.wt,args)
            out, err = p.communicate(timeout=15)
        self.assertEqual((code,p.returncode),(0,0),err)
        self.assertEqual(sum(bool(v.get("duplicate")) for v in (json.loads(out),other)),1)
        self.assertEqual(store.load(self.path)["revision"],1)

    def test_cross_runtime_retry(self):
        self.start()
        request=self.args("implement")
        code, result=answer(self,PY,self.wt,request)
        self.assertEqual(code,0,result)
        original=self.path.read_bytes()
        self.assertTrue(answer(self,RUST,self.wt,request)[1]["duplicate"])
        self.assertEqual(self.path.read_bytes(),original)
        request=self.args("tests")
        self.assertEqual(answer(self,RUST,self.wt,request)[0],0)
        self.assertTrue(answer(self,PY,self.wt,request)[1]["duplicate"])

    def test_corrupt(self):
        self.start()
        args=self.args("implement")
        s=json.loads(self.path.read_bytes())
        s["journal"][0]["request"]="changed"
        self.path.write_text(json.dumps(s))
        original=self.path.read_bytes()
        self.assertEqual(answer(self,PY,self.wt,args),answer(self,RUST,self.wt,args))
        self.assertEqual(self.path.read_bytes(),original)

    def test_concurrent_revisions(self):
        self.start()
        one, two = self.args("implement","one"), self.args("implement","two")
        with subprocess.Popen([RUST,*one],stdout=subprocess.PIPE,stderr=subprocess.PIPE) as p:
            other = answer(self,PY,self.wt,two)
            out, err = p.communicate(timeout=15)
        result = (p.returncode,json.loads(out or err))
        self.assertEqual(p.returncode + other[0],1)
        self.assertEqual((result if p.returncode else other)[1]["reason"],"stale_revision")
        s = store.load(self.path)
        self.assertEqual([r["event_id"] for r in s["journal"]],["init","two" if p.returncode else "one"])

    def test_invalid_journal(self):
        self.start()
        self.pair(self.args("implement"))
        args = self.args("tests")
        for key, value in [("revision",7),("event_id","init"),("step","red"),("next_step","review")]:
            with self.subTest(key=key):
                s = json.loads(self.path.read_bytes())
                s.pop("checksum")
                s["journal"][1][key] = value
                store.atomic(self.path,dict(s,checksum=store.digest(s)))
                raw = self.path.read_bytes()
                for binary in (PY,RUST):
                    code, response = answer(self,binary,self.wt,args)
                    self.assertEqual((code,response["reason"]),(1,"invalid_journal"))
                    self.assertEqual(raw,self.path.read_bytes())
                s["journal"][1].update(revision=1,event_id="0",step="implement",next_step="tests")
                store.persist(s)

    def test_review_merge(self):
        self.start("spec")
        state = store.load(self.path)
        state["gates"]["gate_a"] = "approved"
        state["approvals"]["gate_a"] = dict(flow_id=self.flow,spec_hash=state["spec_hash"])
        state["step"] = "review"
        state["journal"][0]["next_step"] = "review"
        state["last_checks"] = dict(test=dict(exit=0,reason="passed",log=".agents/deliver/test.log"))
        store.persist(state)
        code, view = answer(self,PY,self.wt,("next",))
        self.assertEqual(code,0,view)
        for i,(role,path) in enumerate(view["reports"].items()):
            issue = dict(id=str(i),owner="tester",severity="MAJOR" if i else "MINOR",
                         confidence="CONFIRMED",source=role,rule="validation",location=f"test.py:{10+i}",
                         summary=("Straße lacks test coverage" if i else "STRASSE lacks test coverage"),fix="password=private")
            doc = dict(view["report_fields"],reviewer=role,issues=[issue],positive_notes=["ok"],
                       verdict="OBJECTIONS" if i else "NO_OBJECTIONS")
            Path(path).write_text(json.dumps(doc))
        args = self.args("review")
        def collect(binary):
            code, result=answer(self,binary,self.wt,args)
            self.assertEqual(code,0,result)
            self.assertEqual(result["step"],"tests")
            merged=json.loads((self.data/"reports/merged-0.json").read_bytes())
            proof=store.load(self.path)["journal"][-1]["evidence"]
            self.assertEqual(proof.pop("reports_hash"),store.digest([merged]))
            self.assertEqual(len(proof["issues"]),1)
            roles = ["deliver-correctness-reviewer", "deliver-code-reviewer"]
            self.assertEqual(merged["merged_from"], roles)
            for item in (merged["issues"][0], proof["issues"][0]):
                self.assertEqual(item["sources"], roles)
                self.assertEqual(item["source"], "+".join(roles))
            self.assertEqual(proof["issues"][0]["fix"],"[redacted]")
            merged.pop("created_at")
            return result,proof,merged
        expected=collect(PY)
        store.persist(state)
        self.assertEqual(collect(RUST),expected)

    def test_duplicate_after_change(self):
        self.start()
        args = self.args("implement")
        self.pair(args)
        self.metric.unlink()
        (self.data/"progress.json").unlink()
        Path("outside").write_text("pending")
        before = self.path.read_bytes()
        self.assertTrue(answer(self,RUST,self.wt,args)[1]["duplicate"])
        self.assertEqual(self.path.read_bytes(),before)
        self.assertEqual(json.loads(self.metric.read_bytes()),measurement.project(store.load(self.path)))
        self.assertEqual(json.loads((self.data/"progress.json").read_bytes()),store.progress(store.load(self.path)))
        self.pair(self.args("tests"),"outside_scope")

    def test_gate_invalidation(self):
        self.start("contract-first")
        Path("api").write_text("one")
        self.pair(self.args("contract"))
        self.terminal("approve")
        Path("api").write_text("two")
        self.pair(self.args("invalidate"),"outside_scope")
        Path("api").write_text("one")
        (self.data/"spec.md").write_text("draft")
        self.pair(self.args("spec"))
        Path("api").write_text("two")
        self.assertEqual(self.pair(self.args("invalidate"))["step"],"contract")
        self.assertEqual(store.load(self.path)["approvals"],{})

    def test_major_needs_spec_reviewer(self):
        self.start("spec")
        spec = self.data / "spec.md"
        spec.write_bytes((ROOT / "evals/fixtures/specs/clean-small-feature.md").read_bytes())
        for decision in ("reject", "approve"):
            view = self.pair(self.args("spec"))
            self.pair(self.args("spec_review"), "missing_or_invalid_report")
            role = "deliver-spec-reviewer"
            report = dict(view["report_fields"], reviewer=role, issues=[], verdict="NO_OBJECTIONS")
            Path(view["reports"][role]).write_text(json.dumps(report))
            code, result = answer(self, RUST, self.wt, self.args("spec_review"))
            self.assertEqual((code, result["step"]), (0, "gate_a"))
            self.terminal(decision, wrong=True)
            self.terminal(decision)
            self.assertEqual(store.load(self.path)["step"], "spec" if decision=="reject" else "implement")
            if decision == "reject":
                spec.write_text(spec.read_text() + "\nConfirmed revision.\n")
        self.assert_main_intact()

    def test_external_journal_edit_before_commit(self):
        self.start()
        state = store.load(self.path)
        state["journal"][0]["reason"] = "external edit"

        def edit():
            store.persist(state)
            self.saved = self.path.read_bytes()

        intake.edit_before_commit(self, self.args("implement"), "stale_revision", edit)
        self.assertEqual(self.path.read_bytes(), self.saved)
        self.assertEqual(store.load(self.path), state)

    def test_crash_replay(self):
        self.start()
        args=self.args("implement")
        old=self.path.read_bytes()
        for phase in ["partial","synced"]:
            intake.Recovery.kill(self,self.path,phase,args)
            self.assertEqual(self.path.read_bytes(),old)
        intake.Recovery.kill(self,self.path,"renamed",args)
        committed=self.path.read_bytes()
        self.assertEqual(store.load(self.path)["revision"],1)
        intake.Recovery.kill(self,self.data/"progress.json","committed",args)
        self.assertTrue(answer(self,RUST,self.wt,args)[1]["duplicate"])
        self.assertEqual(self.path.read_bytes(),committed)
        self.assertEqual(json.loads(self.metric.read_bytes()),measurement.project(store.load(self.path)))
        self.assertTrue(answer(self,PY,self.wt,args)[1]["duplicate"])


if __name__ == "__main__":
    unittest.main()
