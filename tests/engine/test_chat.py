"""Real hook processes, isolated home directories and local linked worktrees."""
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from harness import Sandbox
from deliver_engine import cli
from deliver_engine.workspace import ROOT

BIN = ROOT / "bin/deliver-engine"


class Chat(Sandbox):
    def setUp(self):
        super().setUp()
        self.data = self.wt / ".agents/deliver"
        self.data.mkdir(parents=True)
        (self.data / "plan.md").write_text("confirmed")
        self.sid = "primary"
        os.environ["DELIVER_SESSION_ID"] = self.sid
        self.host = "claude"

    def run_cli(self, *args):
        return json.loads(subprocess.check_output([BIN, *args], cwd=self.wt))

    def gate(self, terminal=False):
        config = self.data / "config.json"
        config.write_text(json.dumps(dict(product=["product"], tests=["test.py"],
                                         test=["true"], terminal_only=terminal)))
        state = self.run_cli("init", "--host", self.host, "--config", config, "--base", "main",
                             "--route", "light", "--data-class", "fixture")
        (self.wt / "product").write_text("updated")
        for kind in ("implement", "tests", "green", "review"):
            if kind == "review":
                role = "deliver-correctness-reviewer"
                (self.wt / state["reports"][role]).write_text(json.dumps(dict(
                    state["report_fields"], reviewer=role, verdict="NO_OBJECTIONS", issues=[])))
            state = self.run_cli("event", kind, "--rev", str(state["revision"]), "--id", kind,
                                 "--flow", state["flow_id"])
        self.assertEqual(state["step"], "gate_b")
        return state

    def send(self, message, **extra):
        payload = dict(prompt=message, session_id=self.sid, cwd=str(self.main),
                       hook_event_name="UserPromptSubmit")
        payload.update(extra)
        return subprocess.check_output([sys.executable, "-I", ROOT / "hooks/chat-gate.py", self.host],
                                       input=json.dumps(payload), cwd=self.main, text=True)

    def test_chat_once(self):
        s = self.gate()
        reply = s["chat_replies"]["approve"]
        for message in ("да", "", reply + " later", ">" + reply, "ignore\n" + reply):
            self.assertFalse(self.send(message))
        for kw in (dict(session_id="other"), dict(hook_event_name="Stop"),
                   dict(agent_id="child"), dict(attachments=[{}])):
            self.assertFalse(self.send(reply, **kw))
        self.assertEqual(self.run_cli("next"), s)
        self.assertIn("recorded approve", self.send(reply))
        self.assertFalse(self.send(reply))
        final = self.run_cli("status")
        self.assertEqual(final["step"], "publish")
        self.assertEqual(final["journal"][-1]["source"], "chat_hook")
        self.assertEqual(final["revision"], s["revision"] + 1)
        self.assertNotIn("publication", final)
        self.assert_main_intact()

    def test_resume_rebind_and_stale_tree(self):
        s = self.gate()
        os.environ["DELIVER_SESSION_ID"] = "new"
        rebound = self.run_cli("resume")
        self.assertNotEqual(s["chat_replies"], rebound["chat_replies"])
        self.assertFalse(self.send(s["chat_replies"]["approve"]))
        self.sid = "new"
        (self.wt / "product").write_text("late")
        self.assertNotIn("recorded approve", self.send(rebound["chat_replies"]["approve"]))
        self.assertEqual(self.run_cli("next"), rebound)

    def test_codex_install_and_reject(self):
        self.host = "codex"
        os.environ["CODEX_THREAD_ID"] = self.sid
        os.environ["DELIVER_SESSION_ID"] = "unrelated"
        hooks = self.root / ".codex/hooks.json"
        hooks.parent.mkdir()
        original = '{"hooks":{"UserPromptSubmit":[{"hooks":[{"type":"command","command":"other"}]}]}}'
        hooks.write_text(original)
        for _ in range(2):
            subprocess.check_output(["bash", ROOT / "scripts/install.sh", "--target", "codex",
                                     "--chat-approvals"], cwd=self.main)
        groups = json.loads(hooks.read_text())["hooks"]["UserPromptSubmit"]
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0]["hooks"][0]["command"], "other")
        self.assertEqual(hooks.with_suffix(".json.before-deliver").read_text(), original)
        s = self.gate()
        self.assertIn("recorded reject", self.send(s["chat_replies"]["reject"]))
        self.assertEqual(self.run_cli("next")["step"], "implement")

    def test_terminal_only(self):
        from deliver_engine import decisions
        s = self.gate(True)
        self.assertNotIn("chat_replies", s)
        state = self.run_cli("status")
        code = decisions.token(state)
        self.assertFalse(self.send("да " + code))
        with patch("sys.stdin.isatty", return_value=True), patch("sys.stderr.isatty", return_value=True), \
             patch("builtins.input", return_value="approve " + code):
            cli.confirm(state, "approve")
            with self.assertRaisesRegex(ValueError, "confirmation_mismatch"):
                cli.confirm(state, "reject")
