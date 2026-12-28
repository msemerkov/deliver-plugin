"""Terminal timing and rejection paths, using synthetic prompts only."""
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest

import terminal97
from timing97 import Attempt, LIMIT_NS


class Terminal(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.timer = Attempt(lambda:self.now)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = dict(step="gate_b",branch="pilot97/01-light",revision=7,snapshot="a"*64)

    def test_wait_starts_after_flush(self):
        class Dialog(io.StringIO):
            def isatty(inner):
                return True
            def flush(inner):
                self.now += 100
            def readline(inner, size):
                self.now += LIMIT_NS
                return "reject\n"
        dialog = Dialog()
        self.assertEqual(terminal97.read_input("prompt",self.timer,"gate_a",dialog,dialog),"reject\n")
        self.assertEqual(dialog.getvalue(),"prompt")
        self.assertEqual(self.timer.finish(),dict(elapsed_ns=LIMIT_NS+100,active_ns=100,
                                                  operator_ns={"gate_a":LIMIT_NS}))

    def test_redirected(self):
        with self.assertRaises(ValueError):
            terminal97.read_input("prompt",self.timer,"intake",io.StringIO(),io.StringIO("approve\n"))

    def run_gate(self, code, ask):
        script = """
import sys
print("pilot97/01-light · gate_b · revision 7 · aaaaaaaaaaaa", file=sys.stderr)
print("Verify files and reports independently. Type to confirm:", file=sys.stderr)
print("approve "+sys.argv[1],file=sys.stderr,flush=True)
if sys.stdin.readline():
    open("forwarded","w").close()
"""
        return terminal97.gate([sys.executable,"-IB","-c",script,code],self.root,
                               dict(PATH=os.environ["PATH"]),self.state,self.timer,"ABCDEF",ask)

    def test_wrong_code_or_refusal(self):
        for answer in ("approve ABCDE0\n","reject\n","", "approve ABCDEF\nextra"):
            with self.subTest(answer=answer),self.assertRaisesRegex(ValueError,"not confirmed"):
                self.run_gate("ABCDEF",lambda *args:answer)
            self.assertFalse((self.root/"forwarded").exists())

    def test_changed_prompt(self):
        with self.assertRaisesRegex(ValueError,"unexpected gate prompt"):
            self.run_gate("ABCDE0",lambda *args:self.fail("stale prompt"))
        self.assertFalse((self.root/"forwarded").exists())

    def test_late_answer(self):
        def late(prompt,timer,reason):
            self.now += LIMIT_NS
            return "approve ABCDEF\n"
        with self.assertRaises(TimeoutError):
            self.run_gate("ABCDEF",late)
        self.assertFalse((self.root/"forwarded").exists())

    def test_long_intake_prompt(self):
        import block97
        answer = block97.fixture_input("контроль"*1000+"\naccept fixture\n",self.timer,"intake")
        self.assertEqual(answer,"accept fixture\n")
        self.assertEqual(self.timer.waits,{"intake":0})
