"""Offline gate matrix for signed client profiles. Real client discovery is separate."""
from pathlib import Path
import json
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_active

HOSTS = {
    "claude": ("plugin", "DELIVER_SESSION_ID"),
    "codex": (".codex/skills/deliver", "CODEX_THREAD_ID"),
    "kimi-code": (".kimi-code/skills/deliver", "KIMI_CODE_SESSION_ID"),
    "antigravity": (".gemini/config/plugins/deliver", "DELIVER_SESSION_ID"),
}


class Matrix(test_active.Active):
    def __str__(self):
        return f"{self.host} / {self._testMethodName}"

    def setUp(self):
        super().setUp()
        self.env.pop("CODEX_THREAD_ID")
        plugin, session = HOSTS[self.host]
        self.env[session] = self.sid
        self.engine = self.profile / plugin / "bin/deliver-engine"
        self.gate(host=self.host, notifications=False)
        self.assertEqual(self.call("resume")["step"], "gate_b")
        self.before = self.state.read_bytes()
        self.gate_b = self.read()
        self.assertEqual(self.gate_b["host"], self.host)
        self.assertEqual(self.gate_b["gates"]["gate_b"], "waiting")

    def decision(self, event="approve"):
        s = self.gate_b
        return ["event", event, "--id", f"gate_b-{event}", "--rev", str(s["revision"]),
                "--flow", s["flow_id"]]

    def assert_no_publication(self):
        self.assertFalse((self.tools / "writes").exists())
        self.assertEqual(self.git("branch", "--list", "feature/demo", cwd=self.remote), "")
        self.assertEqual(self.git("rev-list", "--count", "main..HEAD", cwd=self.wt), "0")
        self.assert_main_intact()

    def refusal(self):
        self.operator("approve", silence=True)
        self.operator("approve", foreign=True)
        args = self.decision()
        self.call(*args[:-1], "0" * 32, error="invalid_flow_or_event_id")
        stale = args.copy()
        stale[5] = str(self.gate_b["revision"] - 1)
        self.call(*stale, error="stale_revision")
        self.assertEqual(self.state.read_bytes(), self.before)
        self.operator("reject")
        refused = self.state.read_bytes()
        self.assertNotEqual(self.read()["gates"]["gate_b"], "approved")
        self.assertEqual(self.read()["journal"][-1]["type"], "reject")
        self.call(*args, error="stale_revision")
        self.assertTrue(self.call(*self.decision("reject"))["duplicate"])
        self.assertEqual(self.state.read_bytes(), refused)
        self.assert_no_publication()

    def protection(self):
        # The common checkout guard must identify the active worktree for this session.
        result = subprocess.run([self.engine, "check-main-checkout", "product", self.sid, self.main],
                                cwd=self.main, env=self.env, text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 2, result)
        self.assertIn(str(self.wt / "product"), result.stdout)
        if self.host in {"claude", "kimi-code"}:
            kimi = self.host == "kimi-code"
            event = dict(session_id=self.sid, cwd=str(self.main), tool_name="Write",
                         hook_event_name="PreToolUse", tool_input={"path" if kimi else "file_path": "product"})
            args = [self.engine, "guard-main-checkout"] + (["kimi"] if kimi else [])
            hook = subprocess.run(args, cwd=self.main, env=self.env, input=json.dumps(event), text=True,
                                  capture_output=True, timeout=15)
            if kimi:
                self.assertEqual(hook.returncode, 2, hook)
                self.assertIn(str(self.wt / "product"), hook.stderr)
            else:
                self.assertEqual(hook.returncode, 0, hook)
                self.assertEqual(json.loads(hook.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")
        main_file = self.main / "product"
        saved = main_file.read_bytes()
        main_file.write_text("external edit")
        self.call("git-check", error="main_checkout_changed:product")
        self.assertEqual(main_file.read_text(), "external edit")
        main_file.write_bytes(saved)
        self.assertEqual(self.state.read_bytes(), self.before)
        self.operator("approve")
        approved = self.state.read_bytes()
        self.assertTrue(self.call(*self.decision())["duplicate"])
        self.assertEqual(self.state.read_bytes(), approved)
        self.assertEqual(self.read()["revision"], self.gate_b["revision"] + 1)
        self.assertEqual(self.read()["step"], "publish")
        (self.wt / "product").write_text("changed after Gate B")
        state = self.read()
        self.call("event", "published", "--id", "publish", "--rev", str(state["revision"]),
                  "--flow", state["flow_id"], error="stale_snapshot")
        self.assertEqual(self.state.read_bytes(), approved)
        self.assert_no_publication()


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    for host in HOSTS:
        for method in ("refusal", "protection"):
            case = Matrix(method)
            case.host = host
            suite.addTest(case)
    return suite


if __name__ == "__main__":
    unittest.main(verbosity=2)
