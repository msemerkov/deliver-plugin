"""Private ledger timing, restart, and timed isolated worker controls."""
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import budget_host97 as host
from budget97 import Ledger, Stop
import timing97


class Durable(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root/"private"/"book"
        self.path.parent.mkdir()
        self.book = Ledger.create(self.path,"subscription")
        self.addCleanup(lambda:self.book.close())
        self.now = 0

    def timer(self, resume=False):
        return timing97.Recorded(self.book,"01","light",resume=resume,clock=lambda:self.now)

    def restart(self):
        self.book.close()
        self.book = Ledger(self.path)

    def test_wait_and_downtime(self):
        timer = self.timer()
        self.now = 100
        with timer.operator("gate_a"):
            self.now += 4000
        self.restart()
        self.now += 500
        resumed = self.timer(True)
        self.assertEqual(resumed.finish(),dict(elapsed_ns=4600,active_ns=600,operator_ns={"gate_a":4000}))
        self.restart()
        for resume in (True,False):
            with self.assertRaises(RuntimeError):
                self.timer(resume)

    def test_missing_and_superseded(self):
        with self.assertRaises(RuntimeError):
            self.timer(True)
        first = self.timer()
        with self.assertRaises(RuntimeError):
            self.timer()
        self.timer(True)
        with self.assertRaisesRegex(RuntimeError,"superseded"):
            first.check()

    def test_incompatible_clock(self):
        self.now = 42
        self.timer()
        self.restart()
        with patch.object(timing97,"boot_id",return_value="new"),self.assertRaises(RuntimeError):
            self.timer(True)
        self.now -= 1
        with self.assertRaises(RuntimeError):
            self.timer(True)

    def test_expired_on_restart(self):
        self.timer()
        self.restart()
        self.now = timing97.LIMIT_NS
        with self.assertRaises(TimeoutError):
            self.timer(True)
        self.restart()
        with self.assertRaises(RuntimeError):
            self.timer(True)

    def test_damaged_ledger(self):
        timer = self.timer()
        self.book.path.write_bytes(b"corrupt")
        with self.assertRaises(Stop):
            timer.check()

    def test_kill_during_unfinished_wait(self):
        self.book.close()
        source = """
import os, signal, sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from timing97 import Recorded
from budget97 import Ledger
with Ledger(Path(sys.argv[2])) as book:
    timer = Recorded(book,"01","light",clock=lambda:100)
    with timer.operator("gate_b"):
        os.kill(os.getpid(),signal.SIGKILL)
"""
        proc = subprocess.run([sys.executable,"-IB","-c",source,host.HERE,self.path],
                              timeout=10,capture_output=True)
        self.assertEqual(proc.returncode,-signal.SIGKILL,proc.stderr)
        self.restart()
        self.now = 600
        self.assertEqual(self.timer(True).finish(),dict(elapsed_ns=500,active_ns=500,operator_ns={}))

    @unittest.skipUnless(sys.platform=="darwin","requires sandbox-exec")
    def test_remaining_time_stops_process_group(self):
        worker = self.root/"worker"
        host.workspace(worker)
        timer = self.timer()
        self.restart()
        self.now = timing97.LIMIT_NS-800000000
        timer = self.timer(True)
        begin = time.monotonic_ns()
        timer.clock = lambda:self.now + time.monotonic_ns()-begin
        with self.assertRaisesRegex(Stop,"active time exhausted"):
            host.supervise(self.book,worker,51343,["/bin/sh","-c",
                '(trap "" TERM; sleep 2; echo bad > survivor) & echo yes > started; wait'],
                timeout=10,timer=timer)
        self.assertTrue((worker/"work/started").exists())
        time.sleep(1.7)
        self.assertFalse((worker/"work/survivor").exists())
        self.assertTrue(self.book.data["timing"]["01-light"]["closed"])
        with self.assertRaises(Stop):
            self.book.check()
