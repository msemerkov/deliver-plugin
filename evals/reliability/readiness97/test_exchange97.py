"""Role process boundaries with a real private ledger and synthetic quota."""
import json
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import budget97
import exchange97 as channel
import quota97
import suite97
import timing97


KEY = "pilot97/01-light/tests"


def send(book, timer, **extra):
    request = dict(role="tests",path="test_01.py",binding="a"*64)
    files = {path:b"source" for path in [*suite97.MODULES,"checks.py","task.md"]}
    files["test_01.py"] = None
    files.update(extra)
    return channel.exchange(book,timer,"01","light","tests",request,files)


@unittest.skipUnless(sys.platform=="darwin","requires sandbox-exec")
class Exchange(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.quota = quota97.OfflineSource(89)
        self.book = budget97.Ledger.create(self.root/"book","subscription",quota=self.quota)
        self.addCleanup(self.book.close)
        self.timer = timing97.Recorded(self.book,"01","light")

    def check_pending(self):
        self.book.close()
        with budget97.Ledger(self.root/"book") as recovered:
            self.assertEqual(recovered.report()["pending"],KEY)
            self.assertEqual(recovered.report()["tokens"],600000)
            self.assertIsNone(recovered.data["calls"][KEY]["receipt"])
            with self.assertRaises(budget97.Stop):
                recovered.check()

    def test_scoped_packet(self):
        with self.assertRaises(ValueError):
            send(self.book,self.timer,**{"private.json":b"secret"})
        self.assertEqual(self.quota.reads,0)
        self.assertFalse(self.book.data["calls"])

    def test_quota_before_launch(self):
        self.quota.percent = 90
        with patch.object(channel.subprocess,"Popen") as launch,self.assertRaises(budget97.Stop):
            send(self.book,self.timer)
        launch.assert_not_called()
        self.assertEqual(self.quota.reads,1)

    def test_child_cannot_read_ledger(self):
        worker = self.root/"probe.py"
        worker.write_text(f"""import os
assert 'HOME' not in os.environ
assert not os.listdir('.')
try:
    open({str(self.book.path)!r}).read()
except PermissionError:
    pass
else:
    raise AssertionError('ledger accessible')
""" + channel.WORKER.read_text())
        with patch.object(channel,"WORKER",worker):
            reply = json.loads(send(self.book,self.timer))
        self.assertIn("test_total_type",reply["content"])
        self.assertEqual(self.book.report()["tokens"],90)
        self.assertIsNone(self.book.report()["pending"])
        self.assertEqual(self.quota.reads,1)
        with patch.object(channel.subprocess,"Popen") as launch,self.assertRaises(budget97.Stop):
            send(self.book,self.timer)
        launch.assert_not_called()

    def test_valid_usage_before_reply_limit(self):
        with patch.object(channel.contract97,"OUTPUT_BYTES",50),self.assertRaisesRegex(ValueError,"byte allowance"):
            send(self.book,self.timer)
        self.assertEqual(self.book.report()["tokens"],90)
        self.assertIsNone(self.book.report()["pending"])
        with self.assertRaises(budget97.Stop):
            self.book.check()

    def test_bad_turn_receipt_keeps_reservation(self):
        worker = self.root/"invalid.py"
        worker.write_text(channel.WORKER.read_text().replace("totalTokens=90","totalTokens=91"))
        with patch.object(channel,"WORKER",worker),self.assertRaisesRegex(ValueError,"fixture result"):
            send(self.book,self.timer)
        self.check_pending()

    def test_empty_output(self):
        worker = self.root/"empty.py"
        worker.write_text("pass")
        with patch.object(channel,"WORKER",worker),self.assertRaises(ValueError):
            send(self.book,self.timer)
        self.check_pending()

    def test_oversized_output(self):
        worker = self.root/"flood.py"
        worker.write_text("import sys; sys.stdin.buffer.read(); print('x'*2000000)")
        with patch.object(channel,"WORKER",worker),self.assertRaisesRegex(ValueError,"oversized"):
            send(self.book,self.timer)
        self.check_pending()

    def test_stalled_process(self):
        worker = self.root/"sleep.py"
        worker.write_text("import time; time.sleep(20)")
        with patch.object(channel,"WORKER",worker),patch.object(self.timer,"check",return_value=.4), \
                self.assertRaises(subprocess.TimeoutExpired):
            send(self.book,self.timer)
        self.check_pending()

    def test_death_between_receipt_and_commit(self):
        self.book.close()
        code = """
import os, signal, sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from test_exchange97 import send, quota97, budget97, timing97
with budget97.Ledger(Path(sys.argv[2]),quota=quota97.OfflineSource(89)) as book:
    timer = timing97.Recorded(book,"01","light",resume=True)
    book.finish = lambda *args: os.kill(os.getpid(),signal.SIGKILL)
    send(book,timer)
"""
        proc = subprocess.run([sys.executable,"-IB","-c",code,channel.WORKER.parent,self.book.root],
                              timeout=15,capture_output=True)
        self.assertEqual(proc.returncode,-signal.SIGKILL,proc.stderr)
        self.check_pending()

    def test_interruption_after_commit(self):
        finish = self.book.finish
        def crash(*args):
            finish(*args)
            raise InterruptedError()
        with patch.object(self.book,"finish",crash),self.assertRaises(InterruptedError):
            send(self.book,self.timer)
        self.book.close()
        with budget97.Ledger(self.root/"book") as recovered:
            self.assertEqual(recovered.report()["tokens"],90)
            self.assertIsNone(recovered.report()["pending"])
            with self.assertRaises(budget97.Stop):
                recovered.check()

    def test_mismatched_receipt(self):
        payload = b"query"
        doc = dict(key=KEY,request=channel.batch97.digest(payload),result=channel.batch97.digest(b"ok"),
                   usage=[80,20,10],reply="ok")
        for change in (dict(key="other"),dict(request="old"),dict(reply="changed"),dict(usage=[0,0,0]),
                       dict(usage=[80.,20,10]),dict(extra=True)):
            with self.subTest(change=change),self.assertRaises(ValueError):
                channel.receipt(json.dumps(dict(doc,**change)).encode(),KEY,payload)
        with self.assertRaisesRegex(ValueError,"duplicate"):
            channel.receipt(json.dumps(doc)[:-1].encode()+b',"reply":"ok"}',KEY,payload)
