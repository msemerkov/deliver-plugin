"""Black-box CLI contract. DELIVER_TEST_CLI selects the executable under test."""
import hashlib
import json
import os
from pathlib import Path
import subprocess

from test_chat import ChatFixture


# Sandbox clears the environment. Resolve the candidate before entering it.
DEFAULT = Path(__file__).resolve().parents[2] / "bin/deliver-engine"
CLI = Path(os.environ.get("DELIVER_TEST_CLI", DEFAULT)).absolute()


def canonical_hash(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


class CliContract(ChatFixture):
    def invoke(self, *args, reason=None):
        result = subprocess.run([CLI, *args], cwd=self.wt, text=True, capture_output=True,
                                stdin=subprocess.DEVNULL, timeout=30)
        self.assertEqual(result.returncode, 0 if reason is None else 1, (args, result))
        if reason is not None:
            self.assertEqual(result.stdout, "")
            refusal = json.loads(result.stderr)
            # An external 2.7 baseline has no diagnostic. Keep the original envelope exact.
            if reason == "stale_snapshot" and (CLI == DEFAULT or "diagnostic" in refusal):
                note = refusal.pop("diagnostic")
                self.assertEqual(note["reason"], reason)
                self.assertEqual(note["next_action"], "evidence")
                self.assertEqual(note["evidence"], "deliver-engine evidence")
                self.assertTrue(note["hint"])
            self.assertEqual(refusal, {"accepted": False, "reason": reason})
            return
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout)

    def inventory(self):
        # Include ignored state, reports, metrics, Git metadata and unsaved user edits.
        entries = {}
        for path in self.root.rglob("*"):
            stat = path.lstat()
            entries[path.relative_to(self.root)] = (
                stat.st_mode, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino
            )
        return entries

    def read(self, *args, reason=None):
        before = self.inventory()
        reply = self.invoke(*args, reason=reason)
        after = self.inventory()
        changed = sorted(str(p) for p in before.keys() | after.keys() if before.get(p) != after.get(p))
        self.assertFalse(changed, f"{args} modified {changed}")
        return reply

    def start(self):
        config = self.data / "config.json"
        config.write_text(json.dumps(dict(product=["product"], tests=["test.py"], test=["true"])))
        state = self.invoke("init", "--config", config, "--host", "test", "--base", "main",
                            "--route", "light", "--order", "code-first")
        self.assertEqual(state["step"], "implement")
        self.assertEqual(state["revision"], 0)
        self.assertEqual(state["diff_base"], self.git("rev-parse", "main"))
        return state

    def test_preflight_without_state_is_read_only(self):
        self.read("preflight", reason="[Errno 2] No such file or directory: '.agents/deliver/state.json'")

    def test_advice_cannot_change_active_route(self):
        self.start()
        before = self.read("status")
        advice = self.read("--compact", "recommend-route", "--route", "light", "--class", "patch",
                           "--risk", "payments", "--paths", "product", "--lines", "2",
                           "--coverage", "adequate", "--requirements", "clear")
        self.assertEqual(advice["recommended"], "minor/spec")
        self.assertEqual(self.read("status"), before)

    def test_snapshot_and_next(self):
        # Fix the wire format independently of workspace.tree and workspace.digest.
        for name in (".gitignore", "product"):
            (self.wt / name).chmod(0o644)
        initial = self.start()
        files = {name: "420:" + hashlib.sha256(content).hexdigest()
                 for name, content in [(".gitignore", b".agents/\n"), ("product", b"initial")]}
        self.assertEqual(initial["snapshot"], canonical_hash(files))
        status = self.read("status")
        self.assertEqual(status["before"]["files"], files)
        self.assertEqual(status["version"], 2)
        self.assertEqual(status["mode"], "enforce")
        self.assertEqual(self.read("next"), initial)
        self.assertEqual(initial["expected"], ["implement", "invalidate", "abort"])
        self.assertEqual(initial["reason"], "ok")
        (self.wt / "product").write_bytes(b"changed")
        check = self.read("git-check")
        self.assertTrue(check["git"]["main_unchanged"])
        self.assertEqual(check["git"]["changed_since_event"], ["product"])
        self.assertEqual(self.read("next"), initial)
        self.assert_main_intact()

    def test_invalid_state(self):
        self.start()
        path = self.data / "state.json"
        state = json.loads(path.read_text())
        inconsistent = dict(state, revision=1)
        del inconsistent["checksum"]
        inconsistent["checksum"] = canonical_hash(inconsistent)
        for invalid, reason in [(dict(state, step="publish"), "state_checksum_mismatch"),
                                (inconsistent, "invalid_journal"),
                                ({"version": 99}, "unsupported_state_use_migrate_for_v1")]:
            path.write_text(json.dumps(invalid))
            for command in ("status", "next"):
                with self.subTest(command=command, reason=reason):
                    self.read(command, reason=reason)

    def test_replay(self):
        initial = self.start()
        (self.wt / "product").write_text("fixed")
        args = ["--flow", initial["flow_id"], "--rev", "0", "--id", "implement-1"]
        first = self.invoke("event", "implement", *args)
        self.assertNotIn("duplicate", first)
        self.assertEqual(first["flow_id"], initial["flow_id"])
        self.assertEqual(first["revision"], 1)
        self.assertEqual(first["step"], "tests")
        self.assertEqual(first["expected"], ["tests", "invalidate", "abort"])
        self.assertNotEqual(first["snapshot"], initial["snapshot"])
        saved = self.read("status")
        self.assertEqual(self.invoke("event", "implement", *args), dict(first, duplicate=True))
        self.invoke("event", "abort", *args, reason="conflicting_event_id")
        self.invoke("event", "implement", *args[:-1], "implement-2", reason="stale_revision")
        self.assertEqual(self.read("status"), saved)
        self.assertEqual(self.read("next"), first)
        self.assert_main_intact()

    def test_stale_approval(self):
        # The reference fixture and local hook create an approved state. Only
        # the candidate reads it. No forge connection or publication is needed.
        gate = self.gate()
        self.assertIn("recorded approve", self.send(gate["chat_replies"]["approve"]))
        ready = self.read("preflight")
        self.assertEqual(ready["step"], "publish")
        self.assertEqual(ready["revision"], gate["revision"] + 1)
        self.assertEqual(ready["snapshot"], gate["snapshot"])
        (self.wt / "product").write_text("after approval")
        self.read("preflight", reason="stale_snapshot")
        self.assert_main_intact()
