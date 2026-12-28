"""Fresh interpreter and SIGKILL, including interruption of the rollback itself."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest

import batch97 as batch

HERE = Path(__file__).resolve().parent
NAMES = ["a", "b", "c", "sub/d"]


def state():
    return b"fixture revision 1"


def crash(root, point):
    worker, dst = root / "worker", root / "controller"

    def checkpoint(label):
        if label == point:
            os.kill(os.getpid(), signal.SIGKILL)

    batch.checkpoint = checkpoint
    if point.startswith("undo"):
        batch.recover(dst, state)
    else:
        plan = batch.capture(worker, dst, batch.snapshot(dst, NAMES), NAMES, state(), "implement")
        batch.commit(plan, worker, dst, state, batch.replay)


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.src, self.dst = self.root / "worker", self.root / "controller"
        for path in (self.src, self.dst):
            (path / "sub").mkdir(parents=True)
            (path / "sub/d").write_text("unchanged")
        (self.dst / "a").write_text("old")
        (self.dst / "a").chmod(0o755)
        (self.dst / "b").write_text("deleted")
        (self.src / "a").write_text("new")
        (self.src / "c").write_text("added")
        self.before = batch.snapshot(self.dst, NAMES)
        self.after = batch.snapshot(self.src, NAMES)

    def kill(self, point):
        p = subprocess.run([sys.executable, "-B", __file__, self.root, point], cwd=HERE,
                           capture_output=True, timeout=15)
        self.assertEqual(p.returncode, -signal.SIGKILL, p.stderr)

    def check(self, expected):
        self.assertEqual(batch.snapshot(self.dst, NAMES), expected)
        self.assertFalse(batch.recover(self.dst, state))
        self.assertEqual(list((self.dst / ".agents/batch97").iterdir()), [])

    def test_boundaries(self):
        for point in ["preparing", "prepared", "staged", "apply:a", "apply:b", "apply:c", "verified"]:
            with self.subTest(point=point):
                self.kill(point)
                self.assertEqual(batch.recover(self.dst, state), point != "preparing")
                self.check(self.before)
                self.assertEqual((self.dst / "a").stat().st_mode & 0o777, 0o755)

    def test_after_commit(self):
        self.kill("committed")
        self.check(self.after)

    def test_second_interruption(self):
        self.kill("verified")
        self.kill("undo:a")
        self.assertTrue(batch.recover(self.dst, state))
        self.check(self.before)

    def test_drift(self):
        self.kill("apply:a")
        with self.assertRaises(ValueError):
            batch.recover(self.dst, lambda: b"another revision")
        (self.dst / "sub/d").write_text("local edits")
        with self.assertRaises(ValueError):
            batch.recover(self.dst, state)
        self.assertEqual((self.dst / "a").read_text(), "new")
        self.assertEqual((self.dst / "sub/d").read_text(), "local edits")

    def test_corruption(self):
        self.kill("apply:a")
        pending = self.dst / ".agents/batch97/pending"
        pending.write_bytes(pending.read_bytes().replace(b"old", b"bad"))
        with self.assertRaises(ValueError):
            batch.recover(self.dst, state)
        self.assertTrue(pending.exists())
        self.assertEqual((self.dst / "a").read_text(), "new")

    def test_recovery_command(self):
        state_file = self.dst / ".agents/deliver/state.json"
        state_file.parent.mkdir(parents=True)
        state_file.write_bytes(state())
        self.kill("apply:b")
        for expected in ("restored", "clean"):
            out = subprocess.check_output([sys.executable, "-IB", HERE / "recover97.py", self.dst])
            self.assertEqual(out.decode().strip(), expected)
        self.check(self.before)
        self.assertEqual(state_file.read_bytes(), state())

    def test_busy_controller(self):
        with batch.locked(self.dst):
            with self.assertRaises(BlockingIOError):
                batch.recover(self.dst, state)

    def test_replaced_file(self):
        self.kill("verified")
        (self.dst / "c").write_text("local edits")
        with self.assertRaisesRegex(ValueError, "conflict"):
            batch.recover(self.dst, state)
        self.assertEqual((self.dst / "c").read_text(), "local edits")
        self.assertEqual((self.dst / "a").read_text(), "new")

    def test_replay_is_not_personal_approval(self):
        import verify97
        with self.assertRaisesRegex(ValueError, "isolation evidence"):
            verify97.verify_isolated(verify97.isolated()[:2], verify97.load(), interactive=True)

    def test_redirect(self):
        (self.dst / ".agents").symlink_to(self.src)
        with self.assertRaises(ValueError):
            batch.recover(self.dst, state)
        self.assertFalse((self.src / "batch97").exists())


if __name__ == "__main__":
    crash(Path(sys.argv[1]), sys.argv[2])
