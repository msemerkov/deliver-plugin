"""Requirements inherit outcomes only from the linked GREEN attempt."""
import json
import os
from pathlib import Path
import sys

from harness import Sandbox
import test_cli
import test_schema


RUNNER = """import os
from pathlib import Path
report = Path(".agents/deliver/cases")
if report.exists():
    Path(os.environ["DELIVER_TEST_REPORT"]).write_bytes(report.read_bytes())
"""


class Matrix(Sandbox):
    cmd = test_cli.CommandTests.cmd
    args = test_cli.CommandTests.args
    reports = test_cli.CommandTests.reports
    start = test_cli.CommandTests.start

    def setUp(self):
        super().setUp()
        self.data = self.wt / ".agents/deliver"
        self.data.mkdir(parents=True)
        self.plan = self.data / "plan.md"
        self.plan.write_text("1. normalize\n2. reject duplicates\n3. preserve input")
        self.config = self.data / "config.json"
        self.config.write_text(json.dumps(dict(product=["product"], tests=["test.py"],
                                               test=[sys.executable, "-c", RUNNER])))
        self.mapping = self.data / "matrix.json"
        self.report = self.data / "cases"

    def prepare(self):
        state = self.start()
        (self.wt / "product").write_text("fixed")
        state = self.cmd(*self.args(state))
        (self.wt / "test.py").write_text("pass")
        state = self.cmd(*self.args(state))
        draft = self.cmd("matrix", "--template")
        self.assertEqual([row["id"] for row in draft["requirements"]], ["P1", "P2", "P3"])
        draft["format"] = "pytest"
        draft["requirements"][0]["tests"] = ["test.py::one"]
        draft["requirements"][1]["tests"] = ["test.py::one", "test.py::two"]
        draft["requirements"][2]["gap"] = "manual verification"
        self.mapping.write_text(json.dumps(draft))
        return state

    def cases(self, *names):
        tests = [dict(nodeid="test.py::"+name, outcome="skipped" if name == "two" else "passed",
                      call=dict(outcome="passed"), stdout="sensitive runner detail") for name in names]
        self.report.write_text(json.dumps(dict(tests=tests)))

    def test_light_gate_resume_and_replay(self):
        state = self.prepare()
        self.cases("one", "two")
        args = self.args(state)
        review = self.cmd(*args)
        matrix = self.cmd("matrix")
        self.assertEqual(matrix["status"], "current")
        self.assertEqual(matrix["covered"], ["P1"])
        self.assertEqual(matrix["uncovered"], ["P2", "P3"])
        self.assertEqual(matrix["requirements"][1]["tests"][1]["status"], "skipped")
        self.assertEqual(matrix["requirements"][2]["gap"], "manual verification")
        self.assertEqual(matrix["snapshot"], review["snapshot"])
        self.assertEqual(matrix["spec_hash"], review["spec_hash"])
        self.assertEqual(matrix["green_revision"], review["revision"])
        self.assertNotIn("sensitive runner detail", json.dumps(matrix))
        self.reports(review)
        self.assertEqual(self.cmd(*self.args(review))["step"], "gate_b")
        self.report.unlink()
        self.mapping.unlink()
        os.environ["DELIVER_SESSION_ID"] = "new-session"
        self.assertEqual(self.cmd("resume", "--compact")["matrix"]["covered"], ["P1"])
        self.assertTrue(self.cmd(*args)["duplicate"])
        self.assertEqual(self.cmd("matrix"), matrix)
        saved = self.data / "state.json"
        before = saved.read_bytes()
        if test_schema.VALIDATOR:
            doc = json.loads(before)
            test_schema.VALIDATOR.validate(doc)
            event = doc["journal"][matrix["green_revision"]]
            event["evidence"]["matrix"]["requirements"][0]["tests"][0]["status"] = "skipped"
            self.assertFalse(test_schema.VALIDATOR.is_valid(doc))
        self.plan.write_text("1. new requirement")
        self.assertEqual(self.cmd("next")["matrix"]["status"], "stale")
        self.assertEqual(self.cmd("matrix")["covered"], [])
        self.assertEqual(saved.read_bytes(), before)

    def test_no_credit_for_removed_renamed_duplicate_or_missing_report(self):
        state = self.prepare()
        for cases, status in [(("one",), "passed"), (("renamed",), "missing"),
                              (("one", "one"), "ambiguous"), ((), "unverified")]:
            if cases:
                self.cases(*cases)
            else:
                self.report.unlink()
            review = self.cmd(*self.args(state))
            answer = self.cmd("matrix")
            self.assertEqual(answer["requirements"][0]["tests"][0]["status"], status)
            self.assertEqual(answer["covered"], ["P1"] if status == "passed" else [])
            state = self.cmd(*self.args(review, "invalidate"))
            self.assertEqual(self.cmd("matrix")["status"], "stale")
        self.cases("one")
        self.cmd(*self.args(state))
        (self.wt / "test.py").unlink()
        self.assertEqual(self.cmd("resume")["matrix"]["status"], "stale")
        self.assertFalse(self.cmd("matrix")["covered"])

    def test_invalid_claims(self):
        s = self.prepare()
        draft = json.loads(self.mapping.read_text())
        for field in ("flow_id", "spec_hash", "contract_hash"):
            self.mapping.write_text(json.dumps(dict(draft, **{field: "other"})))
            self.cmd(*self.args(s), error="stale_matrix")
        draft["requirements"][0]["status"] = "covered"
        self.mapping.write_text(json.dumps(draft))
        self.cmd(*self.args(s), error="invalid_matrix")

    def test_spec_inventory(self):
        self.start(route="spec", klass="minor")
        spec = self.data / "spec.md"
        spec.write_text("## Behaviour\n- B1 WHEN a\n- B2 WHEN b\n## Unchanged\n- U1 WHILE c\n")
        draft = self.cmd("matrix", "--template")
        self.assertEqual([r["id"] for r in draft["requirements"]], ["B1", "B2", "U1"])
        self.assertEqual(self.cmd("matrix")["uncovered"], ["B1", "B2", "U1"])

    def test_junit_and_jest_files_and_project_ids(self):
        state = self.prepare()
        draft = json.loads(self.mapping.read_text())
        draft["requirements"] = [dict(id="AUTH-401", tests=["Login.valid"])]
        for fmt in ("junit", "jest"):
            draft["format"] = fmt
            self.mapping.write_text(json.dumps(draft))
            for path in ("test.py", "removed.py"):
                with self.subTest(fmt=fmt, path=path):
                    if fmt == "junit":
                        self.report.write_text(f'<testsuite><testcase classname="Login" name="valid" file="{path}"/></testsuite>')
                    else:
                        case = dict(fullName="Login.valid", status="passed")
                        suite = dict(name=str(self.wt / path), assertionResults=[case])
                        self.report.write_text(json.dumps(dict(testResults=[suite])))
                    review = self.cmd(*self.args(state))
                    result = self.cmd("matrix")
                    self.assertEqual(result["covered"], ["AUTH-401"] if path == "test.py" else [])
                    self.assertIn("P1", result["uncovered"])
                    state = self.cmd(*self.args(review, "invalidate"))

    def test_unreported_green_replaces_previous_matrix(self):
        state = self.prepare()
        self.cases("one")
        review = self.cmd(*self.args(state))
        self.assertEqual(review["matrix"]["covered"], ["P1"])
        state = self.cmd(*self.args(review, "invalidate"))
        self.mapping.unlink()
        self.report.unlink()
        self.cmd(*self.args(state))
        self.assertEqual(self.cmd("matrix")["status"], "missing")
        self.assertFalse(self.cmd("matrix")["covered"])

    def test_jest_source_required(self):
        state = self.prepare()
        draft = json.loads(self.mapping.read_text())
        draft.update(format="jest", requirements=[dict(id="P1", tests=["Login.valid"])])
        self.mapping.write_text(json.dumps(draft))
        for fields in ({}, {"name": ""}, {"name": None}, {"name": 42}, {"name": "  "}):
            with self.subTest(fields=fields):
                case = dict(fullName="Login.valid", status="passed")
                suite = dict(fields, assertionResults=[case])
                self.report.write_text(json.dumps(dict(testResults=[suite])))
                review = self.cmd(*self.args(state))
                result = self.cmd("matrix")
                state = self.cmd(*self.args(review, "invalidate"))
                self.assertEqual(result["covered"], [])
                self.assertEqual(result["requirements"][0]["tests"][0]["status"], "unverified")

    def test_duplicate_contract_ids(self):
        cfg = json.loads(self.config.read_text())
        self.config.write_text(json.dumps(dict(cfg, specs=["first.md", "second.md"])))
        self.start(route="spec", klass="minor")
        (self.wt / "first.md").write_text("- B1 WHEN a\n- U1 WHILE b")
        second = self.wt / "second.md"
        for name in ("B1", "U1"):
            second.write_text(f"- {name} WHEN c")
            self.cmd("matrix", "--template", error="duplicate_requirement:" + name)
        second.write_text("- B2 WHEN c")
        self.assertEqual([r["id"] for r in self.cmd("matrix", "--template")["requirements"]],
                         ["B1", "U1", "B2"])

    def test_manual_mapping_cannot_hide_duplicate_contract(self):
        self.plan.write_text("- B1 WHEN a\n- B1 WHEN b")
        state = self.start()
        (self.wt / "product").write_text("fixed")
        state = self.cmd(*self.args(state))
        (self.wt / "test.py").write_text("pass")
        state = self.cmd(*self.args(state))
        status = self.cmd("status")
        binding = {key: status[key] for key in ("flow_id", "spec_hash", "contract_hash")}
        self.mapping.write_text(json.dumps(dict(binding, format="pytest",
                                                 requirements=[dict(id="B1", tests=["test.py::one"])])))
        self.cases("one")
        self.cmd(*self.args(state), error="duplicate_requirement:B1")
        self.assertEqual(self.cmd("next")["step"], "green")
        self.assertFalse(self.cmd("matrix")["covered"])
