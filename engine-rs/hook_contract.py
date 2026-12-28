"""UserPromptSubmit replay. All positive tests use temporary OS account homes."""

import concurrent.futures
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import chat_contract
from context_contract import ROOT, RUST, answer
from intake_contract import crash_binary
from test_chat import ChatFixture
from deliver_engine import decisions, store


class Hooks(ChatFixture):
    maxDiff = None
    codex = False

    @classmethod
    def setUpClass(cls):
        cls.binary = crash_binary()

    def start(self, **options):
        chat_contract.Replay.start(self, self.codex, **options)
        # Prompt hooks rely on payload + transcript, not the CLI session environment.
        os.environ.pop("CODEX_THREAD_ID", None)
        os.environ.pop("DELIVER_SESSION_ID", None)

    def invoke_hook(self, runner, prompt="да", **extra):
        payload = dict(
            prompt=prompt, session_id=self.sid, cwd=str(self.main), hook_event_name="UserPromptSubmit"
        )
        payload.update(extra)
        env = dict(os.environ, TEST_HOST=self.host)
        if runner == "python":
            cmd = self.host_command(ROOT / "hooks/chat-gate.py", self.host)
        else:
            if self.codex:
                env.update(chat_contract.native_codex_env(self.root, self.binary))
            tools = self.root / "tools"
            env["PATH"] = str(tools)
            if runner == "test":
                cmd = [self.binary, "--ignored", "--exact", "chat::hook::replay", "--nocapture"]
            else:
                cmd = [RUST, "chat-gate", self.host]
        p = subprocess.run(
            cmd,
            cwd=self.root,
            env=env,
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual((p.returncode, p.stderr), (0, ""), p)
        if runner == "test":
            return json.loads(p.stdout.split("HOOK ")[1].splitlines()[0])
        return json.loads(p.stdout) if p.stdout else None

    def setUp(self):
        super().setUp()
        (self.root / "tools").mkdir()
        (self.root / "tools/git").symlink_to(shutil.which("git"))
        if self.codex:
            self.host = "codex"

    def denied(self, prompt="да", silent=False, **kw):
        before = self.path.read_bytes()
        expected = self.invoke_hook("python", prompt, **kw)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(expected, self.invoke_hook("test", prompt, **kw))
        self.assertEqual(self.path.read_bytes(), before)
        if silent:
            self.assertIsNone(expected)
        else:
            self.assertIn("sync-chat", expected["hookSpecificOutput"]["additionalContext"])

    def accept(self, kind, prompt):
        before = self.path.read_bytes()

        def capture(runner):
            self.path.write_bytes(before)
            out = self.invoke_hook(runner, prompt, attachments=[])
            context = out["hookSpecificOutput"]["additionalContext"]
            self.assertIn("recorded " + kind, context)
            final = self.path.read_bytes()
            self.assertIsNone(self.invoke_hook(runner, prompt))
            self.assertEqual(self.path.read_bytes(), final)
            s = json.loads(final)
            self.assertEqual(s.pop("checksum"), store.digest(s))
            self.assertEqual(s["revision"], self.gate_view["revision"] + 1)
            row = s["journal"][-1]
            self.assertEqual(row["source"], "chat_hook")
            self.assertEqual(row["type"], kind)
            self.assertEqual(row["evidence"]["decision_session"], self.sid)
            self.assertEqual(len(row["evidence"]["receipt"]), 64)
            row.pop("at")
            self.assertNotIn("publication", s)
            return out, s

        expected = capture("python")
        self.assertEqual(expected, capture("test"))
        self.assert_main_intact()
        return expected

    def test_auto_and_duplicate(self):
        self.start(auto_publish=True, message="demo")
        self.record_message("да", question=self.question)
        out, s = self.accept("approve", "да")
        self.assertIn("deliver-engine ship", out["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(s["step"], "publish")
        self.assertEqual(self.git("rev-list", "--count", "main..HEAD"), "0")

    def test_reject_and_duplicate(self):
        self.start()
        self.record_message("NO", question=self.gate_view["chat_prompts"]["en"])
        self.assertEqual(self.accept("reject", "NO")[1]["step"], "implement")

    def test_stale_code_and_revision(self):
        self.start()
        state = json.loads(self.path.read_bytes())
        current = decisions.token(state)
        state["revision"] -= 1
        self.gate_view["chat_binding"] = decisions.chat_binding(state)
        self.record_message("да", question=self.question)
        self.denied()
        old = "approve " + decisions.token(state)
        self.record_message(old)
        self.denied(old, silent=True)
        self.denied("approve " + current)
        prompt = "approve " + current.lower()
        self.record_message(prompt)
        self.denied()
        self.accept("approve", prompt)

    def test_superseded_or_unflushed(self):
        self.start()
        self.denied()
        self.record_message("да")
        self.denied()
        self.record_message("да", question=self.question)
        self.record_message("нет", question=self.question)
        self.denied()
        self.record_message("отмена")
        self.denied("нет")

    def test_stale_files(self):
        self.start()
        self.record_message("да", question=self.question)
        (self.wt / "product").write_text("new edit")
        self.denied()

    def test_ignored_payloads(self):
        self.start()
        self.record_message("да", question=self.question)
        for kw in [
            dict(session_id="other"),
            dict(cwd="."),
            dict(cwd=str(self.root)),
            dict(agent_id="a"),
            dict(attachments=["file"]),
            dict(hook_event_name="Stop"),
            dict(prompt="да, опубликуй"),
        ]:
            with self.subTest(kw=kw):
                self.denied(silent=True, **kw)

    def test_ambiguous_worktrees(self):
        self.start()
        self.record_message("да", question=self.question)
        other = self.root / "second"
        self.git("worktree", "add", "-b", "feature/other", str(other), cwd=self.main)
        copy = other / ".agents/deliver/state.json"
        copy.parent.mkdir(parents=True)
        copy.write_bytes(self.path.read_bytes())
        self.denied(silent=True)

    def test_late_flush_then_sync(self):
        self.start()
        self.denied()
        self.record_message("да", question=self.question)
        os.environ["CODEX_THREAD_ID" if self.codex else "DELIVER_SESSION_ID"] = self.sid
        result = chat_contract.Replay.invoke(self, True, "sync-chat")
        self.assertEqual(result["step"], "publish")
        self.denied(silent=True)
        self.assertEqual(json.loads(self.path.read_bytes())["revision"], self.gate_view["revision"] + 1)

    def test_session_rebound(self):
        self.start()
        self.record_message("да", question=self.question)
        os.environ["CODEX_THREAD_ID" if self.codex else "DELIVER_SESSION_ID"] = "new"
        view = self.run_cli("resume")
        self.assertNotEqual(view["chat_binding"], self.gate_view["chat_binding"])
        self.denied(silent=True)
        self.sid = "new"
        self.record_message("да", question=self.question)
        self.denied()

    def test_receipt_already_in_journal(self):
        self.start()
        path = self.record_message("да", question=self.question)
        stamp = json.loads(path.read_text().splitlines()[-1])["timestamp"]
        state = json.loads(self.path.read_bytes())
        state.pop("checksum")
        state["journal"][-1]["evidence"]["receipt"] = store.digest([self.host, self.sid, stamp, "да"])
        store.atomic(self.path, dict(state, checksum=store.digest(state)))
        before = self.path.read_bytes()
        result = self.invoke_hook("test")
        self.assertIn("sync-chat", result["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(before, self.path.read_bytes())

    def test_terminal_only(self):
        self.start(terminal=True)
        self.record_message("да")
        self.denied(silent=True)

    def test_competing_hooks(self):
        self.start()
        self.record_message("да", question=self.question)
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            outputs = list(pool.map(self.invoke_hook, ["python", "test", "test"]))
        self.assertEqual(sum(bool(v) for v in outputs), 1, outputs)
        s = json.loads(self.path.read_bytes())
        self.assertEqual(s.pop("checksum"), store.digest(s))
        self.assertEqual(s["revision"], self.gate_view["revision"] + 1)
        self.assertEqual(sum(r["source"] == "chat_hook" for r in s["journal"]), 1)
        self.assertEqual(s["step"], "publish")

    def test_binary_ignores_home_and_transcript_path(self):
        self.sid = os.urandom(16).hex()
        os.environ["DELIVER_SESSION_ID"] = self.sid
        self.start()
        fake = self.record_message("да", question=self.question)
        before = self.path.read_bytes()
        result = self.invoke_hook("binary", transcript_path=str(fake))
        self.assertIn("sync-chat", result["hookSpecificOutput"]["additionalContext"])
        self.assertIsNone(self.invoke_hook("binary", "hello"))
        self.assertEqual(before, self.path.read_bytes())


class Codex(Hooks):
    codex = True

    def test_mixed_registration_disables_chat(self):
        self.start()
        hooks = self.root / ".codex/hooks.json"
        commands = [shlex.join([str(RUST), "chat-gate", "codex"]),
                    "python3 -I '/old plugin/hooks/chat-gate.py' codex"]
        data = dict(hooks=dict(UserPromptSubmit=[
            dict(hooks=[dict(type="command", command=cmd)]) for cmd in commands]))
        hooks.write_text(json.dumps(data))
        code, out = answer(self, RUST, self.wt, ("next",))
        self.assertEqual(code, 0, out)
        self.assertNotIn("chat_binding", out)

    def test_native_registration(self):
        self.start()
        hooks = self.root / ".codex/hooks.json"
        for binary, allowed in [(RUST, True), (self.root / "other", False)]:
            cmd = dict(type="command", command=f"{shlex.quote(str(binary))} chat-gate codex")
            hooks.write_text(json.dumps(dict(hooks=dict(UserPromptSubmit=[dict(hooks=[cmd])]))))
            code, out = answer(self, RUST, self.wt, ("next",))
            self.assertEqual(code, 0, out)
            self.assertEqual("chat_binding" in out, allowed)
            if allowed:
                self.assertEqual(out["chat_binding"], self.gate_view["chat_binding"])


if __name__ == "__main__":
    unittest.main()
