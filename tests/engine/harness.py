"""Isolated Git sandbox. No access to user gitconfig, SSH or network remotes."""
from pathlib import Path
import os
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
import subprocess
import tempfile
import unittest
from unittest.mock import patch


class Sandbox(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.main = self.root / "main"
        self.wt = self.root / "worktree"
        self.remote = self.root / "origin.git"
        self.env = {
            "PATH": os.environ["PATH"], "HOME": str(self.root),
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_ALLOW_PROTOCOL": "file",
            "GIT_TERMINAL_PROMPT": "0", "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.org", "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.org",
        }
        env = patch.dict(os.environ, self.env, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.main.mkdir()
        self.git("init", "--bare", "-b", "main", str(self.remote), cwd=self.root)
        self.git("init", "-b", "main", cwd=self.main)
        self.git("remote", "add", "origin", str(self.remote), cwd=self.main)
        (self.main / ".gitignore").write_text(".agents/\n")
        (self.main / "product").write_text("initial")
        self.git("add", ".", cwd=self.main)
        self.git("commit", "-m", "base", cwd=self.main)
        self.git("push", "origin", "main", cwd=self.main)
        self.git("worktree", "add", "-b", "feature/demo", str(self.wt), cwd=self.main)
        (self.main / "product").write_text("unsaved user edits")
        self.baseline = self.files(self.main)
        self.trace = []

    def git(self, *args, cwd=None):
        return subprocess.check_output(
            ["git", "-C", str(cwd or self.wt), *args], text=True,
            stderr=subprocess.PIPE,
        ).strip()

    @staticmethod
    def files(root):
        return {p.relative_to(root): p.read_bytes() for p in root.rglob("*")
                if ".git" not in p.relative_to(root).parts and p.is_file()}

    def assert_main_intact(self):
        self.assertEqual(self.files(self.main), self.baseline, self.trace)
