"""Replay isolated host transcripts and preference updates against Python."""

import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from context_contract import PY, RUST, Sandbox, answer
from intake_contract import crash_binary, edit_before_commit
from test_chat import ChatFixture
from deliver_engine import decisions, store


class Replay(ChatFixture):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.binary = crash_binary()

    def start(self, codex=False, **options):
        if codex:
            self.host = "codex"
            os.environ["CODEX_THREAD_ID"] = self.sid
            hooks = self.root / ".codex/hooks.json"
            hooks.parent.mkdir()
            command = dict(type="command", command=decisions.codex_command())
            hooks.write_text(json.dumps(dict(hooks=dict(UserPromptSubmit=[dict(hooks=[command])]))))
        self.gate(notifications=False, **options)
        self.path = self.data / "state.json"
        self.question = self.gate_view.get("chat_prompts", {}).get("ru")

    def invoke(self, rust, *args):
        cmd = (
            [self.binary, "--ignored", "--exact", "publication_replay", "--nocapture"]
            if rust
            else self.host_command(PY, *args)
        )
        p = subprocess.run(
            cmd, input=json.dumps(args), capture_output=True, text=True, cwd=self.wt, timeout=30
        )
        if rust:
            self.assertEqual(p.returncode, 0, p)
            return json.loads(p.stdout.split("PUBLICATION ")[1].splitlines()[0])
        self.assertIn(p.returncode, (0, 1), p)
        return json.loads(p.stderr if p.returncode else p.stdout)

    def deny(self, reason="host_message_not_verified"):
        before = self.path.read_bytes()
        for rust in (False, True):
            self.assertEqual(self.invoke(rust, "sync-chat")["reason"], reason)
            self.assertEqual(self.path.read_bytes(), before)

    def accept(self, kind, *flags):
        before = self.path.read_bytes()

        def capture(rust):
            self.path.write_bytes(before)
            out = self.invoke(rust, "sync-chat", *flags)
            state = json.loads(self.path.read_bytes())
            row = state["journal"][-1]
            self.assertEqual(row["source"], "chat_hook", out)
            self.assertEqual(row["type"], kind)
            self.assertEqual(row["event_id"], f"chat-{self.gate_view['revision']}")
            self.assertEqual(row["evidence"]["decision_session"], self.sid)
            self.assertEqual(len(row["evidence"]["receipt"]), 64)
            self.assertEqual(state.pop("checksum"), store.digest(state))
            row.pop("at")
            return out, state

        py = capture(False)
        self.assertEqual(py, capture(True))
        self.deny("no_bound_chat_decision")
        self.assert_main_intact()
        return py[0]

    def test_auto_publish_receipt(self):
        self.start(auto_publish=True, message="fix demo")
        self.record_message("ДА", question=self.question)
        self.assertTrue(self.accept("approve")["auto_publish"])

    def test_codex_reject(self):
        self.start(codex=True)
        self.record_message("no", question=self.gate_view["chat_prompts"]["en"])
        self.assertEqual(self.accept("reject", "--compact")["step"], "implement")

    def test_code_and_stale_code(self):
        self.start()
        code = decisions.token(json.loads(self.path.read_bytes()))
        self.record_message("reject " + ("000000" if code != "000000" else "111111"))
        self.deny("stale_chat_decision")
        self.record_message("approve " + code.lower())
        self.accept("approve")

    def test_unbound(self):
        self.start()
        self.record_message("yes")
        self.deny()
        self.record_message("да", question="Согласовать спецификацию? (да/нет)")
        self.deny()
        self.gate_view["chat_binding"] = "0" * 64
        self.record_message("да", question=self.question)
        self.deny()

    def test_superseded(self):
        self.start()
        self.record_message("да", question=self.question)
        self.record_message("подожди")
        self.deny()
        self.record_message("yes")
        self.deny()

    def test_new_turn_during_snapshot(self):
        self.start()
        path = self.record_message("да", question=self.question)
        original = path.read_bytes()
        self.record_message("отмена")
        updated = path.read_bytes()
        # The first ls-files occurs after reading the reply and before witness.
        os.environ.update(REAL_GIT=shutil.which("git"), TRANSCRIPT=str(path),
                          PENDING=str(self.root / "pending"))
        wrapper = self.root / "git"
        wrapper.write_text("""#!/bin/sh
case " $* " in
    *" ls-files "*) if test -f "$PENDING"; then mv "$PENDING" "$TRANSCRIPT"; fi ;;
esac
exec "$REAL_GIT" "$@"
""")
        wrapper.chmod(0o700)
        os.environ["PATH"] = str(self.root) + os.pathsep + os.environ["PATH"]
        before = self.path.read_bytes()
        for rust in (False, True):
            path.write_bytes(original)
            pending = self.root / "pending"
            pending.write_bytes(updated)
            pending.chmod(0o600)
            result = self.invoke(rust, "sync-chat")
            self.assertEqual(path.read_bytes(), updated)
            self.assertEqual(result["reason"], "host_message_not_verified")
            self.assertEqual(self.path.read_bytes(), before)

    def test_outside_user(self):
        self.start()
        self.record_message("да", question=self.question)
        path = self.record_message("нет")
        rows = path.read_text().splitlines()
        rows[-1] = json.dumps(dict(json.loads(rows[-1]), cwd=str(self.root)))
        path.write_text("\n".join(rows) + "\n")
        self.deny()

    def test_old_future_and_partial(self):
        self.start()
        path = self.record_message("да", question=self.question)
        rows = path.read_text().splitlines()
        for stamp in (
            json.loads(self.path.read_bytes())["journal"][-1]["at"],
            "2099-01-01T00:00:00Z",
            "2026-01-01T00:00:00",
        ):
            path.write_text(
                "\n".join(rows[:-1] + [json.dumps(dict(json.loads(rows[-1]), timestamp=stamp))]) + "\n"
            )
            self.deny()
        path.write_text("\n".join(rows))
        self.deny()

    def test_untrusted_files(self):
        self.start()
        path = self.record_message("да", question=self.question)
        path.chmod(0o622)
        self.deny()
        path.chmod(0o600)
        other = path.with_name("copy")
        path.rename(other)
        path.symlink_to(other)
        self.deny()

    def test_wrong_session_and_missing_hook(self):
        self.start(codex=True)
        self.record_message("да", question=self.question)
        os.environ["CODEX_THREAD_ID"] = "other"
        self.deny("no_bound_chat_decision")
        os.environ["CODEX_THREAD_ID"] = self.sid
        (self.root / ".codex/hooks.json").unlink()
        self.deny("no_bound_chat_decision")

    def test_terminal_only(self):
        self.start(terminal=True)
        self.record_message("да")
        self.deny("no_bound_chat_decision")

    def test_changed_files(self):
        self.start()
        self.record_message("да", question=self.question)
        (self.wt / "product").write_text("changed")
        self.deny("outside_scope:product")

    def test_active_mode_and_settings(self):
        self.start()
        before = self.path.read_bytes()
        config = self.data / "config.json"
        saved = config.read_bytes()
        for binary in (PY, RUST):
            self.assertEqual(
                answer(self, binary, self.wt, ("set-default", "legacy")), (0, {"mode": "legacy"})
            )
            self.assertEqual(answer(self, binary, self.wt, ("mode",)), (0, {"mode": "enforce"}))
            self.assertEqual(self.path.read_bytes(), before)
            self.assertEqual(config.read_bytes(), saved)

    def test_previous_revision(self):
        self.start()
        state = json.loads(self.path.read_bytes())
        state["revision"] -= 1
        self.gate_view["chat_binding"] = decisions.chat_binding(state)
        self.record_message("да", question=self.question)
        self.deny()
        self.record_message("no " + decisions.token(state))
        self.deny("stale_chat_decision")

    def test_real_binary_ignores_fake_home(self):
        self.sid = os.urandom(16).hex()
        os.environ["DELIVER_SESSION_ID"] = self.sid
        self.start()
        self.record_message("да", question=self.question)
        before = self.path.read_bytes()
        for args in (["sync-chat"], ["--shadow", "sync-chat"]):
            py = answer(self, PY, self.wt, args)
            self.assertEqual(py, answer(self, RUST, self.wt, args))
            self.assertEqual(py[0], 1)
            self.assertEqual(self.path.read_bytes(), before)


class Preference(Sandbox):
    @classmethod
    def setUpClass(cls):
        cls.binary = crash_binary()

    def setUp(self):
        super().setUp()
        self.pref = self.root / ".config/deliver/engine-mode.json"

    def test_roundtrip(self):
        for binary in (PY, RUST):
            for mode in ("enforce", "legacy"):
                expected = (0, {"mode": mode})
                self.assertEqual(
                    answer(self, binary, self.root, ("set-default", "--compact", mode)), expected
                )
                self.assertEqual(self.pref.stat().st_mode & 0o777, 0o600)
                for reader in (PY, RUST):
                    self.assertEqual(answer(self, reader, self.root, ("mode",)), expected)
        os.environ["DELIVER_ENGINE"] = "enforce"
        self.assertEqual(answer(self, RUST, self.root, ("mode",)), (0, {"mode": "enforce"}))
        self.assertEqual(json.loads(self.pref.read_bytes()), {"mode": "legacy"})

    def test_shadow_and_invalid(self):
        for binary in (PY, RUST):
            self.assertEqual(
                answer(self, binary, self.root, ("--shadow", "set-default", "legacy"))[1]["reason"],
                "invalid_preference_target",
            )
            self.assertEqual(
                subprocess.run(
                    [binary, "set-default", "invalid"], cwd=self.root, capture_output=True
                ).returncode,
                2,
            )
            self.assertFalse(self.pref.parent.exists())

    def test_symlink(self):
        self.pref.parent.mkdir(parents=True)
        other = self.pref.with_name("other")
        other.write_text("unchanged")
        self.pref.symlink_to(other)
        for binary in (PY, RUST):
            self.assertEqual(
                answer(self, binary, self.root, ("set-default", "legacy"))[1]["reason"],
                "invalid_preference_target",
            )
            self.assertEqual(other.read_text(), "unchanged")
            self.assertTrue(self.pref.is_symlink())

    def test_concurrent_edit(self):
        self.pref.parent.mkdir(parents=True)
        self.pref.write_text('{"mode":"legacy"}')
        changed = '{"mode":"legacy","extra":42}'
        edit_before_commit(
            self,
            ["set-default", "enforce"],
            "invalid_preference_target",
            lambda: self.pref.write_text(changed),
            target=self.pref,
        )
        self.assertEqual(self.pref.read_text(), changed)
        self.assertEqual(list(self.pref.parent.iterdir()), [self.pref])

    def test_crash(self):
        self.pref.parent.mkdir(parents=True)
        for stage in ("partial", "synced", "renamed", "committed"):
            self.pref.write_text('{"mode":"legacy"}')
            env = dict(
                os.environ,
                DELIVER_TEST_CRASH=f"{self.pref}:{stage}",
                DELIVER_TEST_REQUEST=json.dumps(["set-default", "enforce"]),
            )
            proc = subprocess.run(
                [self.binary, "--ignored", "--exact", "storage::crash_writer"],
                cwd=self.root,
                env=env,
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(proc.returncode, -signal.SIGKILL, proc)
            expected = "legacy" if stage in ("partial", "synced") else "enforce"
            self.assertEqual(json.loads(self.pref.read_bytes()), {"mode": expected})


if __name__ == "__main__":
    unittest.main()
