"""Non-light workflows using the actual CLI, linter, validators and report merger."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

from harness import Sandbox

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "lib"))
from deliver_engine import cli


class MajorRoutes(Sandbox):
    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        self.confirm = patch.object(cli, "confirm")
        self.operator = self.confirm.start()
        self.addCleanup(self.confirm.stop)

    def invoke(self, *args, error=None):
        out, err = StringIO(), StringIO()
        with patch.object(sys, "argv", ["deliver-engine", *args]), redirect_stdout(out), redirect_stderr(err):
            rc = cli.main()
        self.trace.append(args[:2])
        self.assertEqual(rc, int(error is not None), (self.trace, out.getvalue(), err.getvalue()))
        if error is not None:
            self.assertIn(error, err.getvalue(), self.trace)
        else:
            return json.loads(out.getvalue())

    def send(self, step, error=None):
        s = self.view
        self.assertEqual(step, s["step"], self.trace)
        kind = "approve" if step.startswith("gate_") else step
        answer = self.invoke("event", kind, "--id", step, "--flow", s["flow_id"],
                             "--rev", str(s["revision"]), error=error)
        if error is None:
            self.view = answer
            guide = answer["instructions"]
            self.assertEqual(guide["actions"], answer["expected"])
            self.assertEqual(self.invoke("--compact", "resume")["instructions"], guide)
            self.assertEqual(self.invoke("--compact", "handoff")["instructions"], guide)
            if answer["step"] in ("spec_review", "review"):
                self.assertEqual(set(guide["required_roles"]), set(answer["reports"]))
                for role in answer["reports"]:
                    if role == "deliver-spec-linter":
                        self.invoke("handoff", "--role", role, error="role_not_allowed_at_step")
                        continue
                    worker = self.invoke("handoff", "--role", role)
                    self.assertEqual(worker["instructions"]["required_roles"], [role])
                    self.assertEqual(worker["instructions"]["actions"], [])
                    self.assertNotIn("expected", worker)
                    self.assertTrue(Path(worker["instructions"]["path"]).is_file())

    def play(self, route, order):
        config = self.root / "profile.json"
        config.write_text(json.dumps({
            "tests": ["test.py"], "product": ["product"], "contracts": ["contract.txt"],
            "build": [sys.executable, "-c", "compile(open('test.py').read(), 'test.py', 'exec')"],
            "test": [sys.executable, "test.py"], "expected_failure": "expected normalized output"
        }))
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
        spec.write_bytes((ROOT / "evals/fixtures/specs/clean-small-feature.md").read_bytes())
        self.send("spec")
        self.assertEqual(set(self.view["reports"]), {"deliver-spec-linter", "deliver-spec-reviewer"})
        self.report("deliver-spec-reviewer")
        self.send("spec_review")
        self.send("gate_a")
        script = ('from pathlib import Path\n'
                  'assert Path("product").read_text() == "alice@example.com", "expected normalized output"\n')
        if order == "tests-first":
            Path("test.py").write_text(script)
            self.send("red")
            mapping = self.invoke("matrix", "--template")
            self.assertEqual(mapping["format"], "script")
            mapping["requirements"][0]["tests"] = ["test.py"]
            Path(".agents/deliver/matrix.json").write_text(json.dumps(mapping))
        product.write_text("alice@example.com")
        self.send("implement")
        if order == "code-first":
            Path("test.py").write_text(script)
            self.send("tests")
        self.send("green")
        self.assertEqual(set(self.view["reports"]), {"deliver-code-reviewer", "deliver-correctness-reviewer"})
        self.report("deliver-correctness-reviewer")
        self.send("review", error="missing_or_invalid_report")
        self.report("deliver-code-reviewer")
        self.send("review")
        proof = self.invoke("evidence")
        self.assertFalse(proof["blockers"])
        self.assertEqual(len(proof["review"]["reviewers"]), 2)
        if order == "tests-first":
            self.assertEqual(proof["matrix"]["covered"], ["B1"])
            self.assertEqual(proof["red"]["reason"], "expected_failure")
        self.send("gate_b")
        self.assertEqual(self.view["step"], "publish", self.trace)
        self.assertEqual(self.operator.call_count, 2 if route == "spec" else 3)
        self.assert_main_intact()

    def report(self, role):
        Path(self.view["reports"][role]).write_text(json.dumps(dict(
            self.view["report_fields"], reviewer=role, verdict="NO_OBJECTIONS", issues=[])))

    def test_spec(self):
        self.play("spec", "code-first")

    def test_prototype_first(self):
        self.play("prototype-first", "code-first")

    def test_contract_first(self):
        self.play("contract-first", "tests-first")
        result = self.invoke("matrix")
        self.assertEqual(result["covered"], ["B1"])
        self.assertEqual(result["uncovered"], ["B2", "U1"])
        Path("contract.txt").write_text("different interface")
        self.assertEqual(self.invoke("matrix")["status"], "stale")
