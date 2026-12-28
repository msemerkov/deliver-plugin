"""Replay the six read commands on states produced by the Python engine."""
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from release_fixture import NATIVE
ROOT = HERE.parent
RUST = HERE / "target/debug/deliver-engine"
PYTHON = ROOT / "bin/deliver-engine"
os.environ.pop("DELIVER_TEST_CLI", None)
sys.path.insert(0, str(ROOT / "tests/engine"))
import test_cli_contract as contract
import test_matrix
import test_evidence
import test_chat
import test_budget
import test_routes_cli

COMMANDS = {"status", "evidence", "matrix", "preflight", "doctor", "git-check"}


class Compare:
    inventory = contract.CliContract.inventory
    maxDiff = None

    def compare(self, *args, cwd=None):
        def run(binary, env):
            p = subprocess.run([binary, *args], cwd=cwd or self.wt, env=env, timeout=30,
                               capture_output=True, text=True, stdin=subprocess.DEVNULL)
            self.assertIn(p.returncode, (0, 1), p)
            self.assertEqual(p.stdout if p.returncode else p.stderr, "")
            return p.returncode, json.loads(p.stderr if p.returncode else p.stdout)
        if NATIVE and "doctor" in args:
            link = self.root / ".codex/skills/deliver/bin/deliver-engine"
            if link.is_symlink():
                link.unlink()
                link.symlink_to(PYTHON)
        expected = run(PYTHON, os.environ)
        if NATIVE and "doctor" in args:
            link = self.root / ".codex/skills/deliver/bin/deliver-engine"
            if link.is_symlink():
                link.unlink()
                link.symlink_to(RUST)
        before = self.inventory()
        with tempfile.TemporaryDirectory() as tools:
            (Path(tools) / "git").symlink_to(shutil.which("git"))
            actual = run(RUST, os.environ if "doctor" in args else dict(os.environ, PATH=tools))
        self.assertEqual(before, self.inventory())
        if "task_budget" in expected[1] and "task_budget" in actual[1]:
            a = actual[1]["task_budget"]["used"]
            b = expected[1]["task_budget"]["used"]
            self.assertIn(a["seconds"] - b["seconds"], (0, 1))
            a["seconds"] = b["seconds"]
        if NATIVE and "doctor" in args:
            self.assertEqual(actual[0], expected[0])
            old, new = expected[1], actual[1]
            self.assertEqual(new["runtime"], "rust")
            self.assertEqual(new["local_tools"], new["checks"]["git"] and new["checks"]["engine"])
            self.assertEqual(new["forge_cli"], old["forge_cli"])
            self.assertEqual(new["authentication"], old["authentication"])
            for name in ("python3", "python_version", "bash", "jq", "chat_hook"):
                self.assertNotIn(name, new["checks"])
            for name in ("git", "engine", "skill", "origin", "push_matches_origin",
                         "authenticated", "gh", "glab", "claude_session", "codex_hook_registered"):
                self.assertEqual(new["checks"].get(name), old["checks"].get(name), name)
            if "codex_skill" in old:
                self.assertEqual(new["codex_skill"]["reason"], old["codex_skill"]["reason"])
                self.assertEqual(new["codex_skill"]["status"], old["codex_skill"]["status"])
                self.assertFalse(new["checks"]["codex_hook_trusted"])
            else:
                self.assertFalse(new["checks"]["claude_hooks_manifest"])
            # The clean Codex fixture uses terminal approvals without a hook.
            # A modified or linked skill and the incomplete Claude fixture must fail.
            terminal = bool(old["checks"].get("codex_install")
                            and not old["checks"].get("codex_hook_registered"))
            self.assertEqual(new["client_ready"], terminal)
            self.assertFalse(new["ok"])
            self.assertEqual(new["publication_ready"], bool(old["checks"].get("authenticated")))
            return new
        self.assertEqual(actual, expected, args)
        return actual[1]


class Contract(Compare, contract.CliContract):
    def read(self, *args, reason=None):
        if COMMANDS.intersection(args):
            self.compare(*args)
        return super().read(*args, reason=reason)


class Routes(Compare, test_routes_cli.MajorRoutes):
    def invoke(self, *args, error=None):
        if args[0] == "event":
            self.compare("git-check")
        result = super().invoke(*args, error=error)
        if args[0] in COMMANDS:
            self.compare(*args)
        if not error and args[0] == "event" and result["step"] in ("review", "gate_b", "publish"):
            self.compare("status", "--compact")
            self.compare("preflight")
            self.compare("evidence")
        return result


class Read(Compare, test_chat.ChatFixture):
    invoke = contract.CliContract.invoke
    start = contract.CliContract.start

    def test_six_commands(self):
        self.start()
        for name in sorted(COMMANDS):
            with self.subTest(name=name):
                self.compare(name)

    def test_shadow(self):
        self.start()
        self.invoke("--shadow", "init", "--host", "test", "--base", "main",
                    "--route", "light", "--config", self.data / "config.json")
        for cmd in sorted(COMMANDS - {"doctor"}):
            with self.subTest(cmd=cmd):
                self.compare("--shadow", cmd, "--compact")

    def test_status_all(self):
        self.start()
        other = self.main / ".agents/deliver"
        other.mkdir(parents=True)
        path = other / "state.json"
        path.write_text('{"version":1,"current_step_name":"legacy"}')
        report = self.compare("--compact", "status", "--all", cwd=self.main)
        self.assertEqual(len(report["flows"]), 2)
        path.write_text("invalid")
        self.assertEqual(len(self.compare("status", "--all")["errors"]), 1)
        path.unlink()
        path.symlink_to(self.data / "state.json")
        self.assertEqual(len(self.compare("status", "--all")["errors"]), 1)
        self.compare("status", "--compact")

    def test_guards(self):
        self.start()
        (self.wt / "product").write_text("pending")
        self.compare("--compact", "git-check")
        self.compare("preflight")
        (self.wt / "test.py").write_text("forbidden")
        self.assertEqual(self.compare("git-check")["reason"], "outside_scope:test.py")
        self.git("add", "product")
        self.compare("git-check")
        (self.main / "product").write_text("main edit")
        self.compare("preflight")

    def test_lock_serializes_git_check(self):
        self.start()
        with (self.data / "engine.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with subprocess.Popen([RUST, "git-check"], cwd=self.wt, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True) as child:
                try:
                    with self.assertRaises(subprocess.TimeoutExpired):
                        child.communicate(timeout=0.25)
                    (self.wt / "test.py").write_text("pending after lock")
                finally:
                    fcntl.flock(lock, fcntl.LOCK_UN)
                out, err = child.communicate(timeout=10)
        self.assertEqual((child.returncode, out), (1, ""))
        self.assertEqual(json.loads(err), self.compare("git-check"))

    def test_sidecar_is_untrusted(self):
        s = self.start()
        folder = self.data / "checks" / s["flow_id"] / "0" / "1"
        folder.mkdir(parents=True)
        (folder / "test.json").write_text('{"exit":true,"reason":"secret=foo"}')
        (folder / "rejected.json").touch()
        (folder.parent / "2").symlink_to(folder)
        attempt, = self.compare("evidence")["attempts"]
        self.assertEqual(attempt["checks"], {"test": {"reason": "unknown", "exit": None}})
        self.assertFalse(attempt["accepted"])
        self.assertTrue(attempt["rejected"])

    def test_reject_invalid_approval_or_green(self):
        gate = self.gate()
        self.assertIn("recorded approve", self.send(gate["chat_replies"]["approve"]))
        path = self.data / "state.json"
        s = json.loads(path.read_text())
        s.pop("checksum")
        s["approvals"]["gate_b"]["flow_id"] = "another"
        path.write_text(json.dumps(dict(s, checksum=contract.canonical_hash(s))))
        self.assertEqual(self.compare("preflight")["reason"], "approval_required")
        s["last_checks"]["test"]["exit"] = 1
        path.write_text(json.dumps(dict(s, checksum=contract.canonical_hash(s))))
        self.assertEqual(self.compare("git-check")["reason"], "required_local_check_not_passed:test")

    def test_publication(self):
        gate = self.gate()
        self.compare("evidence", "--compact")
        self.compare("status", "--compact")
        self.assertIn("recorded approve", self.send(gate["chat_replies"]["approve"]))
        self.compare("preflight", "--compact")
        self.compare("git-check")
        (self.wt / "product").write_text("changed")
        self.assertEqual(self.compare("preflight")["reason"], "stale_snapshot")
        self.compare("git-check")

    def test_redaction_and_compact(self):
        self.start()
        name = "token=private-value"
        (self.wt / name).write_text("unexpected")
        self.assertEqual(self.compare("git-check")["reason"], "outside_scope:[redacted]")
        (self.wt / name).unlink()
        for i in range(20):
            (self.wt / (str(i) + "x"*30)).touch()
        self.assertTrue(self.compare("--compact", "preflight")["truncated"])

    def test_doctor_without_python(self):
        with tempfile.TemporaryDirectory() as tools:
            (Path(tools) / "git").symlink_to(shutil.which("git"))
            report = json.loads(subprocess.check_output([RUST, "doctor"], cwd=self.wt,
                                                       env=dict(os.environ, PATH=tools)))
        if NATIVE:
            self.assertTrue(report["local_tools"])
            self.assertNotIn("python3", report["checks"])
            self.assertNotIn("python_version", report["checks"])
            self.assertFalse(report["ok"])
            return
        self.assertFalse(report["checks"]["python3"])
        self.assertFalse(report["checks"]["python_version"])
        self.assertFalse(report["ok"])

    def test_doctor(self):
        installed = self.root / ".codex/skills/deliver"
        (installed / "bin").mkdir(parents=True)
        (installed / "bin/deliver-engine").symlink_to(PYTHON)
        entry = installed / "SKILL.md"
        source = ROOT / "skills/deliver/SKILL.md"
        shutil.copyfile(source, entry)
        clean = self.compare("doctor")
        self.assertTrue(clean["checks"]["codex_install"])
        if NATIVE:
            self.assertTrue(clean["client_ready"])
            self.assertEqual(clean["codex_hook"]["status"], "not_registered")
        entry.write_text("edited")
        self.compare("--compact", "doctor")
        entry.unlink()
        entry.symlink_to(source)
        self.compare("doctor")
        os.environ["CLAUDE_PLUGIN_ROOT"] = str(ROOT)
        os.environ["PATH"] = str(self.root) + os.pathsep + os.environ["PATH"]
        for host, name in [("github", "gh"), ("gitlab", "glab")]:
            tool = self.root / name
            tool.write_text('#!/bin/sh\necho secret\ntest "$*" = "auth status" && test "$GH_PROMPT_DISABLED" = 1\n')
            tool.chmod(0o755)
            self.git("remote", "set-url", "origin", f"git@{host}.com:owner/project.git")
            self.assertTrue(self.compare("doctor")["checks"]["authenticated"])
            tool.write_text("#!/bin/sh\necho token=secret >&2\nexit 1\n")
            self.assertFalse(self.compare("doctor")["checks"]["authenticated"])


class Matrix(Compare, test_matrix.Matrix):
    def cmd(self, *args, **kwargs):
        if "matrix" in args:
            self.compare(*args)
        return super().cmd(*args, **kwargs)


class Evidence(Compare, test_evidence.Evidence):
    def cmd(self, *args, **kwargs):
        if "evidence" in args:
            self.compare(*args)
        return super().cmd(*args, **kwargs)


class Budget(Compare, test_budget.Budget):
    def cmd(self, *args, **kwargs):
        if COMMANDS.intersection(args):
            self.compare(*args)
        return super().cmd(*args, **kwargs)

    def test_read_budget(self):
        self.init(tokens=10)
        for args in [("status",), ("--compact", "status"), ("evidence",), ("preflight",)]:
            self.compare(*args)


if __name__ == "__main__":
    unittest.main()
