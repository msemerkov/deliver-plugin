"""OS boundary and process group tests for the disposable block controller."""
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

import budget_host97 as host
from budget97 import Ledger, Stop


@unittest.skipUnless(sys.platform == "darwin", "macOS isolation")
class Guard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.worker = base / "worker"
        host.workspace(self.worker)
        private = base / "private"
        private.mkdir()
        self.book = Ledger.create(private / "budget", "subscription")
        self.addCleanup(self.book.close)

    def test_protected(self):
        link = self.worker / "work/link"
        link.symlink_to(self.book.path)
        before = self.book.path.read_bytes()
        host.supervise(self.book, self.worker, 51343, ["/bin/sh", "-ec",
            'test -z "$OPENAI_API_KEY$GH_TOKEN"; echo ok > allowed; ! cat link && ! (echo bad > link)'])
        self.assertEqual(before, self.book.path.read_bytes())
        self.assertTrue((link.parent / "allowed").exists())

    def test_timeout(self):
        with self.assertRaisesRegex(Stop, "timeout"):
            host.supervise(self.book, self.worker, 51343, ["/bin/sh", "-c",
                '(trap "" TERM; sleep 2; echo bad > survivor) & echo yes > started; wait'], timeout=.6)
        self.assertTrue((self.worker / "work/started").exists())
        time.sleep(1.7)
        self.assertFalse((self.worker / "work/survivor").exists())
        with self.assertRaises(Stop):
            self.book.check()

    def test_observer_death(self):
        # The independent guard must receive EOF even when the observer cannot run finally.
        self.book.close()
        source = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import budget_host97 as host
with host.Ledger(Path(sys.argv[2])) as book:
    host.supervise(book, Path(sys.argv[3]), 51343, ["/bin/sh","-c",
        "echo yes > started; sleep 2; echo bad > survivor"])
"""
        with subprocess.Popen([sys.executable, "-IB", "-c", source, host.HERE, self.book.root,
                               self.worker]) as proc:
            try:
                for _ in range(100):
                    if (self.worker / "work/started").exists():
                        break
                    time.sleep(.05)
                self.assertTrue((self.worker / "work/started").exists())
            finally:
                proc.kill()
                proc.wait()
        time.sleep(2.2)
        self.assertFalse((self.worker / "work/survivor").exists())
