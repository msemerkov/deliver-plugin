"""Regression tests for the disposable checkout used by offline.py."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import offline


class Archive(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.env = offline.environment(self.root / "home")
        self.source = self.root / "source with spaces"
        self.source.mkdir()
        self.current = self.source / "evals/reliability"
        self.archive = self.root / "archive"

    def git(self, *args, cwd=None):
        return subprocess.check_output(["git", *args], cwd=cwd or self.source, env=self.env)

    def prepare(self):
        with patch.object(offline, "PROJECT", self.source), patch.object(offline, "HERE", self.current):
            offline.prepare(self.archive, self.env)

    def test_pins_support_but_reads_changes_from_worktree(self):
        self.git("init", "--quiet", "--template=")
        self.git("fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                 str(offline.PROJECT), offline.SUPPORT)
        # The source contains no engine tree and has a modified controller,
        # a deleted test and a new test that is not staged.
        self.git("checkout", "--quiet", offline.SUPPORT, "--", "evals/reliability/experiment93")
        edited = self.current / "experiment93/control.py"
        added = self.current / "experiment93/test_local.py"
        deleted = self.current / "experiment93/test_host.py"
        edited.write_text("# current checkout\n")
        added.write_text("# new test\n")
        deleted.unlink()
        self.prepare()
        for path in (edited, added):
            copied = self.archive / path.relative_to(self.source)
            self.assertEqual(copied.read_bytes(), path.read_bytes())
            self.assertFalse(copied.samefile(path))
        self.assertFalse((self.archive / deleted.relative_to(self.source)).exists())
        for rev, name in [(offline.REFERENCE, "bin/deliver-engine"),
                          (offline.REFERENCE, "lib/deliver_engine/token_audit.py"),
                          (offline.SUPPORT, "engine-rs/host_submit.py")]:
            self.assertFalse((self.source / name).exists())
            self.assertEqual((self.archive / name).read_bytes(), self.git("show", rev + ":" + name))
        self.assertFalse(self.git("remote", cwd=self.archive))
        self.assertFalse((self.archive / ".git/objects/info/alternates").exists())
        for commit in offline.INPUTS:
            self.git("cat-file", "-e", commit + "^{commit}", cwd=self.archive)

    def test_shallow_history_fails_before_running_tests(self):
        self.git("init", "--quiet", "--template=")
        self.git("fetch", "--depth=1", "--quiet", "--no-tags", "--no-write-fetch-head",
                 str(offline.PROJECT), offline.SUPPORT)
        with self.assertRaisesRegex(RuntimeError, "fetch-depth"):
            self.prepare()

    def test_no_live_opt_ins_or_inherited_git_overrides(self):
        keys = ["P93_CODEX_LOOPBACK", "P94_OFFLINE_CLI", "P96_LOCAL", "OPENAI_API_KEY",
                "CODEX_HOME", "GITHUB_TOKEN", "GIT_DIR", "PYTHONPATH"]
        with patch.dict(os.environ, dict.fromkeys(keys, "inherited")):
            env = offline.environment(self.root / "isolated")
        self.assertEqual(env["GIT_ALLOW_PROTOCOL"], "file")
        self.assertTrue(set(keys).isdisjoint(env))

    def test_empty_or_all_skipped_cannot_pass(self):
        for body in ("", "    @unittest.skip('CLI disabled')\n    def test_cli(self): pass\n"):
            with self.subTest(body=body):
                if body:
                    (self.source / "test_empty.py").write_text(
                        "import unittest\nclass Case(unittest.TestCase):\n" + body)
                with self.assertRaises(subprocess.CalledProcessError) as failed:
                    offline.run_suite(self.source, self.env, text=True, capture_output=True)
                self.assertIn("no passing tests", failed.exception.stderr)
                self.assertNotIn("\nOK", failed.exception.stderr)
                if body:
                    self.assertIn("skipped 'CLI disabled'", failed.exception.stderr)

    def test_mixed_suite_reports_skips_and_preserves_failures(self):
        path = self.source / "test_mixed.py"
        path.write_text("""import unittest
class Case(unittest.TestCase):
    @unittest.skip("CLI disabled")
    def test_cli(self): pass
    def test_local(self): pass
""")
        result = offline.run_suite(self.source, self.env, text=True, capture_output=True)
        self.assertIn("skipped 'CLI disabled'", result.stderr)
        self.assertIn("test_local", result.stderr)
        path.write_text(path.read_text() + "    def test_bad(self): self.fail('broken')\n")
        with self.assertRaises(subprocess.CalledProcessError) as failed:
            offline.run_suite(self.source, self.env, text=True, capture_output=True)
        self.assertIn("FAIL: test_bad", failed.exception.stderr)
