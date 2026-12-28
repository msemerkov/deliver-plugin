import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import batch97 as batch
import runner97


class Changes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.src, self.dst = root / "work", root / "private"
        for folder in (self.src, self.dst):
            (folder / "src").mkdir(parents=True)
            (folder / "src/a").write_text("before")
        (self.src / "src/a").write_text("after")
        (self.src / "b").write_text("new")
        self.base = batch.snapshot(self.dst, ["src/a", "b"])
        self.state = b"revision1"

    def capture(self):
        return batch.capture(self.src, self.dst, self.base, ["src/a", "b"], self.state, "implement")

    def test_prompt_larger_than_terminal_buffer(self):
        (self.src / "b").write_bytes(b"x" * 64000)
        plan = self.capture()
        self.assertEqual(batch.replay(plan), "approve " + plan.token)

    def test_batch(self):
        plan = self.capture()
        batch.commit(plan, self.src, self.dst, lambda: self.state, batch.replay)
        self.assertEqual((self.dst / "src/a").read_text(), "after")
        self.assertEqual((self.dst / "b").read_text(), "new")
        with self.assertRaises(ValueError):
            batch.commit(plan, self.src, self.dst, lambda: self.state, batch.replay)

    def test_reject(self):
        plan = self.capture()
        for reply in ("reject", "approve", "approve " + self.capture().token):
            plan = self.capture()
            with self.assertRaises(ValueError):
                batch.commit(plan, self.src, self.dst, lambda: self.state, lambda _: reply)
            with self.assertRaisesRegex(ValueError, "consumed"):
                batch.commit(plan, self.src, self.dst, lambda: self.state, batch.replay)
        self.assertFalse((self.dst / "b").exists())

    def test_late_addition(self):
        (self.src / "b").unlink()
        def decide(plan):
            (self.src / "b").write_bytes(b"late")
            return "approve " + plan.token
        with self.assertRaisesRegex(ValueError, "stale"):
            batch.commit(self.capture(), self.src, self.dst, lambda: self.state, decide)

    def test_changes_during_review(self):
        for target in (self.src / "b", self.dst / "src/a", None):
            plan = self.capture()
            def change(p):
                if target:
                    target.write_text("changed")
                else:
                    self.state = b"revision2"
                return "approve " + p.token
            with self.assertRaises(ValueError):
                batch.commit(plan, self.src, self.dst, lambda: self.state, change)
            self.assertFalse((self.dst / "b").exists())
            if target:
                target.write_text("before" if target.parent.name == "src" else "new")

    def test_paths(self):
        for path in (".git/config", "../a", "/a", ".agents/state.json", "a//b", "b\n", "B", "foo/.git/x"):
            with self.assertRaises(ValueError):
                batch.snapshot(self.src, ["b", path])
        (self.src / "alias").symlink_to(self.dst / "src")
        with self.assertRaises(OSError):
            batch.snapshot(self.src, ["alias/a"])

    def test_interruption(self):
        plan = self.capture()
        replace = os.replace
        def fail(src, dest):
            if dest.name == "a":
                raise OSError()
            replace(src, dest)
        with patch("os.replace", side_effect=fail), self.assertRaises(OSError):
            batch.commit(plan, self.src, self.dst, lambda: self.state, batch.replay)
        self.assertFalse((self.dst / "b").exists())
        self.assertEqual((self.dst / "src/a").read_text(), "before")

    def test_pipe_and_control_characters(self):
        import io
        (self.src / "b").write_bytes(b"\x1b[2J")
        plan = self.capture()
        self.assertNotIn("\x1b", plan.summary())
        with self.assertRaises(ValueError):
            batch.dialog(plan, io.StringIO(), io.StringIO())

    def test_removed_and_unchanged(self):
        (self.src / "src/a").unlink()
        plan = self.capture()
        batch.commit(plan, self.src, self.dst, lambda: self.state, batch.replay)
        self.assertFalse((self.dst / "src/a").exists())

    @unittest.skipUnless(os.uname().sysname == "Darwin", "macOS isolation")
    def test_runner(self):
        script = f'''import os, socket
assert "HOME" not in os.environ
assert open("product").read() == "good"
for operation in (lambda: open({str(self.dst / "src/a")!r}), lambda: open("product","w"),
                  lambda: open("other","w"), lambda: socket.socket().connect(("127.0.0.1",12345)),
                  lambda: os.fork()):
    try:
        operation()
    except PermissionError:
        continue
    raise RuntimeError("unconfined test")
'''
        def run(code):
            return runner97.run((("check.py", code.encode()), ("product", b"good")), "check.py")
        self.assertEqual(run(script), 0)
        self.assertEqual(run("raise SystemExit(42)"), 42)
        with self.assertRaises(RuntimeError):
            run("raise SystemExit(1)")
        import subprocess
        with self.assertRaises(subprocess.TimeoutExpired):
            runner97.run((("loop.py", b"while True: pass"),), "loop.py", timeout=0.25)
        with self.assertRaises(ValueError):
            runner97.run((("../test", b"bad"),), "../test")


class Evidence(unittest.TestCase):
    def test_decisions_and_phases(self):
        import verify97
        for key in ["approval", "tests", "file", "runner"]:
            rows = verify97.isolated()
            row = rows[1]
            if key == "approval":
                row["imports"]["red"]["approval"] = row["imports"]["implement"]["approval"]
            if key == "tests":
                row["isolated_tests"]["green"] = 42
            if key == "file":
                del row["imports"]["implement"]["files"]["detail.txt"]
            if key == "runner":
                row["runner"] = "missing"
            with self.subTest(key=key), self.assertRaises(ValueError):
                verify97.verify_isolated(rows, verify97.load())
