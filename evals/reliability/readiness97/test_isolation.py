"""No model, host credentials or publisher needed."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import isolation97 as isolation


class Boundaries(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.worker = self.root / "worker"
        self.worker.mkdir()
        self.private = self.root / "controller"
        self.private.mkdir()
        self.journal = self.private / "state.json"
        self.journal.write_text("fixture")

    def test_overlap(self):
        for other in (self.root, self.worker, self.worker / "nested"):
            other.mkdir(exist_ok=True)
            with self.assertRaises(ValueError):
                isolation.layout(self.worker, other)

    def test_redirect(self):
        link = self.root / "link"
        link.symlink_to(self.worker)
        with self.assertRaises(ValueError):
            isolation.layout(link, self.private)

    def test_untrusted_resume(self):
        base = dict(step="gate_b", config=dict(terminal_only=True), flow_id="one")
        self.assertTrue(isolation.can_observe(base, "one"))
        for changes in (dict(step="publish"), dict(flow_id="other"), dict(config={}),
                        dict(config=dict(terminal_only=True, auto_publish=True))):
            self.assertFalse(isolation.can_observe(dict(base, **changes), "one"))

    @unittest.skipUnless(sys.platform == "darwin", "macOS Seatbelt")
    def test_inheritance(self):
        for path in ("work", "scratch", "status", "store/profiles/active/.codex"):
            (self.worker / path).mkdir(parents=True)
        for link, dest in [("link", self.journal), ("dir", self.private)]:
            (self.worker / "work" / link).symlink_to(dest)
        cmd, env = isolation.command(self.worker, self.private, 54321)
        self.assertNotIn("GH_TOKEN", env)
        for name in (str(self.journal), "link", "dir/state.json"):
            # Start a second process under the same policy.
            proc = subprocess.run([*cmd, "/bin/sh", "-c",
                'echo ok > allowed && /bin/sh -c \'! cat "$1" && ! (echo fail > "$1")\' x "$1"',
                "probe", name], env=env, cwd=self.worker / "work", capture_output=True, timeout=10)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual((self.worker/"work/allowed").read_text(), "ok\n")
            self.assertEqual(self.journal.read_text(), "fixture")

    def test_no_fallback(self):
        from unittest.mock import patch
        with patch.object(isolation.sys, "platform", "unsupported"):
            with self.assertRaises(RuntimeError):
                isolation.command(self.worker, self.private, 54321)

    @unittest.skipUnless(sys.platform == "darwin", "macOS Seatbelt")
    def test_policy_inputs(self):
        for port in (True, 0, 65536, "1234"):
            with self.assertRaises(ValueError):
                isolation.command(self.worker, self.private, port)
        (self.worker / "work").symlink_to(self.private)
        with self.assertRaisesRegex(ValueError, "redirected"):
            isolation.command(self.worker, self.private, 1234)

    @unittest.skipUnless(sys.platform == "darwin", "macOS Seatbelt")
    def test_read_only_inputs_and_execution(self):
        profile = self.worker / "store/profiles/active/.codex"
        for folder in (profile, self.worker / "work", self.worker / "scratch"):
            folder.mkdir(parents=True)
        cmd, env = isolation.command(self.worker, self.private, 54321)
        for path in (profile / "config.toml", profile / "hooks.json", self.worker / "observe.py",
                     self.private / "new", self.worker / "targets.json"):
            proc = subprocess.run([*cmd, "/bin/sh", "-c", 'echo fail > "$1"', "probe", path],
                                  env=env, cwd=self.worker, capture_output=True, timeout=10)
            self.assertNotEqual(proc.returncode, 0)
            self.assertFalse(path.exists())
        publisher = self.private / "publisher"
        publisher.write_text("#!/bin/sh\nexit 0\n")
        publisher.chmod(0o700)
        proc = subprocess.run([*cmd, publisher], env=env, cwd=self.worker, capture_output=True, timeout=10)
        self.assertNotEqual(proc.returncode, 0)


class Evidence(unittest.TestCase):
    def test_incomplete_or_changed(self):
        import verify97
        baseline = verify97.load()
        with self.assertRaises(ValueError):
            verify97.verify_isolated(verify97.isolated()[:-2], baseline)
        for i, key, value in ((0, "writes", []), (1, "protected", ["journal"]), (3, "policy", ""),
                              (5, "native", ["gate_b"]), (7, "shared_tmp", False), (7, "turns", 4)):
            with self.subTest(key=key):
                records = verify97.isolated()
                records[i][key] = value
                with self.assertRaises(ValueError):
                    verify97.verify_isolated(records, baseline)
