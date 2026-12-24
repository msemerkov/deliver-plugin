"""Parity of repeated inspections with full file reads."""
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

from harness import Sandbox
from deliver_engine import store, workspace as ws


class Snapshots(Sandbox):
    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        ws.DATA.mkdir(parents=True)
        (ws.DATA / "plan.md").write_text("confirmed")
        config = ws.DATA / "config.json"
        config.write_text(json.dumps(dict(product=["product"], tests=["test.py"], test=["true"])))
        subprocess.check_output([ws.ROOT / "bin/deliver-engine", "init", "--route", "light",
                                 "--base", "main", "--config", config])
        self.state = store.load(store.STATE)

    def parity(self):
        expected = ws.checkout(".")
        actual = ws.inspect(self.state)
        self.assertEqual(actual, expected)
        return actual

    def test_reuse_and_publication(self):
        with patch.object(ws, "fingerprint", wraps=ws.fingerprint) as read:
            self.assertEqual(ws.inspect(self.state), self.state["before"])
            self.assertLess(read.call_count, 4)
            read.reset_mock()
            ws.inspect(dict(self.state, step="publish"))
            self.assertEqual(read.call_count, 4)

    def test_edits_modes_and_index(self):
        file = Path("product")
        original = file.stat()
        self.git("update-index", "--assume-unchanged", "product")
        file.write_text("changed")
        os.utime(file, ns=(original.st_atime_ns, original.st_mtime_ns))
        self.assertNotEqual(self.parity()["files"], self.state["before"]["files"])
        file.chmod(0o600)
        self.parity()
        self.git("update-index", "--no-assume-unchanged", "product")
        self.git("add", "product")
        self.assertNotEqual(self.parity()["index"], self.state["before"]["index"])
        file.rename("renamed\nwith\ttab")
        self.parity()
        file.symlink_to("other")
        self.assertEqual(self.parity()["files"]["product"], "link:other")
        file.unlink()
        self.parity()

    def test_dirty_main_and_untracked(self):
        Path("test.py").write_text("new")
        self.assertIn("test.py", self.parity()["files"])
        (self.main / "product").write_text("other user changes")
        with self.assertRaisesRegex(ValueError, "main_checkout_changed:product"):
            ws.inspect(self.state)

    def test_missing_corrupt_or_untrusted_cache(self):
        for state in (dict(self.state, fingerprint_cache=None), self.state):
            if state is self.state:
                ws.CACHE.write_bytes(b"x" * 32)
            with patch.object(ws, "fingerprint", wraps=ws.fingerprint) as read:
                self.assertEqual(ws.inspect(state), self.state["before"])
                self.assertEqual(read.call_count, 4)
        ws.CACHE.unlink()
        self.parity()
        ws.CACHE.symlink_to("state.json")
        self.parity()

    def test_parent_symlink_and_nested_tracked_files(self):
        nested = Path("nested")
        nested.mkdir()
        (nested / "child").write_text("data")
        self.git("add", "nested")
        capture = bytearray()
        previous = ws.checkout(".", capture=capture)
        nested.rename("renamed")
        nested.symlink_to("renamed")
        reuse = ({bytes(capture[i:i+32]) for i in range(0, len(capture), 32)}, ws.CACHE.stat())
        for options in ({}, dict(reuse=reuse, previous=previous["files"])):
            with self.assertRaisesRegex(ValueError, "symlink_parent"):
                ws.checkout(".", **options)

    def test_index_only_and_skip_worktree(self):
        before = self.state["before"]
        blob = self.git("hash-object", "-w", ".gitignore")
        self.git("update-index", "--cacheinfo", "100644," + blob + ",product")
        staged = self.parity()
        self.assertNotEqual(staged["index"], before["index"])
        self.assertEqual(staged["files"], before["files"])
        with self.assertRaisesRegex(ValueError, "HEAD_or_index_changed"):
            ws.guard(self.state, staged, "implement")
        self.git("restore", "--staged", "product")
        self.git("update-index", "--skip-worktree", "product")
        Path("product").write_text("changed")
        self.assertNotEqual(self.parity()["files"], before["files"])

    def test_never_reuse_unverified_previous_value(self):
        self.state["before"]["files"]["product"] = "420:" + "0" * 64
        self.parity()

    def test_changed_during_worker_and_ignored_files(self):
        (ws.DATA / "ignored").write_text("not tracked")
        self.assertEqual(self.parity(), self.state["before"])
        Path("product").write_text("changed")
        updated = self.parity()
        self.state["before"] = updated
        Path("product").write_text("another")
        with self.assertRaisesRegex(ValueError, "outside_scope:product"):
            ws.guard(self.state, self.parity(), "tests")
