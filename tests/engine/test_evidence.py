"""Gate B reads the accepted review, never a later edit to a report."""
import json
import os

from harness import Sandbox
from deliver_engine.workspace import digest
import test_cli
import test_schema


class Evidence(Sandbox):
    cmd = test_cli.CommandTests.cmd
    args = test_cli.CommandTests.args
    start = test_cli.CommandTests.start
    reports = test_cli.CommandTests.reports

    def setUp(self):
        # Reuse the CLI fixture layout without inheriting its test cases.
        super().setUp()
        self.data = self.wt / ".agents/deliver"
        self.data.mkdir(parents=True)
        self.state = self.data / "state.json"
        (self.data / "plan.md").write_text("confirmed plan")
        self.config = self.data / "config.json"
        self.config.write_text(json.dumps(dict(product=["product"], tests=["test.py"],
                                                test=["python3", "-B", "test.py"])))

    def gate(self):
        s = self.start()
        (self.wt / "product").write_text("fixed")
        s = self.cmd(*self.args(s))
        (self.wt / "test.py").write_text('print("private-output")')
        s = self.cmd(*self.args(s))
        s = self.cmd(*self.args(s))
        self.reports(s)
        path = self.wt / next(iter(s["reports"].values()))
        doc = json.loads(path.read_text())
        doc.update(deviations=["extra guard", "example --password private-demo"], positive_notes=["private-note"])
        doc["issues"].append(dict(id="M1", severity="MINOR", owner="tester",
                                  confidence="CONFIRMED", rule="quality", location="test.py:1", summary="missing assertion",
                                  fix="token=private-value", source=doc["reviewer"], raw="private-raw"))
        path.write_text(json.dumps(doc))
        gate = self.cmd(*self.args(s))
        path.unlink()
        return gate

    def test_resume_and_read_only(self):
        gate = self.gate()
        saved = self.files(self.wt)
        proof = self.cmd("evidence")
        self.assertEqual(self.files(self.wt), saved)
        if test_schema.VALIDATOR:
            doc = json.loads(self.state.read_text())
            test_schema.VALIDATOR.validate(doc)
            del doc["journal"][-1]["evidence"]["issues"]
            self.assertFalse(test_schema.VALIDATOR.is_valid(doc))
        self.assertEqual(proof["blockers"], [])
        self.assertEqual(proof["changed_files"], ["product", "test.py"])
        self.assertEqual(proof["review"]["issues"][0]["summary"], "missing assertion")
        self.assertEqual(proof["deviations"], ["extra guard", "[redacted]"])
        self.assertNotIn("private-demo", self.state.read_text())
        self.assertEqual(proof["checks"]["test"]["sha256"], gate["last_checks"]["test"]["sha256"])
        self.assertTrue(proof["attempts"][0]["accepted"])
        self.assertNotIn("private-", json.dumps(proof))
        os.environ["DELIVER_SESSION_ID"] = "resume"
        for command in ("resume", "next"):
            self.assertEqual(self.cmd(command, "--compact")["evidence"], "deliver-engine evidence")
        self.assertEqual(self.cmd("evidence"), proof)
        self.cmd(*self.args(gate, "approve"), error="operator_terminal_required")

    def test_log_drift_blocks_approval(self):
        gate = self.gate()
        log = self.wt / gate["last_checks"]["test"]["log"]
        log.write_text("changed")
        for _ in range(2):
            self.assertIn("invalid_artifact:test", self.cmd("evidence")["blockers"])
            self.assertNotIn("approve", self.cmd("next")["expected"])
            self.cmd(*self.args(gate, "approve"), error="incomplete_gate_evidence")
            log.unlink(missing_ok=True)

    def test_missing_review_and_stale_tree(self):
        gate = self.gate()
        (self.wt / "product").write_text("changed")
        self.assertIn("stale_snapshot", self.cmd("evidence")["blockers"])
        (self.wt / "product").write_text("fixed")
        state = json.loads(self.state.read_text())
        state.pop("checksum")
        state["journal"][-1]["evidence"].pop("issues", None)
        state["checksum"] = digest(state)
        self.state.write_text(json.dumps(state))
        self.cmd(*self.args(gate, "approve"), error="incomplete_gate_evidence")
        self.assertIn("invalidate", self.cmd("next")["expected"])

    def test_handoff_gate_consistent(self):
        gate = self.gate()
        self.assertIn("approve", self.cmd("handoff")["expected"])
        (self.wt / gate["last_checks"]["test"]["log"]).unlink()
        for command in ("next", "resume", "handoff"):
            view = self.cmd(command)
            self.assertNotIn("approve", view["expected"], command)
            self.assertEqual(view["instructions"]["actions"], view["expected"])
            self.assertEqual(view["instructions"]["required_roles"], ["orchestrator"])
            self.assertEqual(view["evidence_blockers"], ["invalid_artifact:test"])
            self.assertEqual(view["evidence"], "deliver-engine evidence")

    def test_sensitive_arguments(self):
        from deliver_engine.gate_evidence import clean
        for flag in ("--password", "--api-key", "--access-token", "--client-secret",
                     "--passwd", "--authorization", "--token", "--private-key", "--cookie"):
            for separator in (" ", "=", "\t"):
                with self.subTest(flag=flag, separator=separator):
                    text = f"example {flag}{separator}private-demo"
                    result = clean({"review": [{"summary": text}], "deviations": [text],
                                    "publication_plan": {"message": text}, "matrix": {"gap": text}})
                    self.assertNotIn("private-demo", json.dumps(result))
        self.assertEqual(clean("test token handling"), "test token handling")
