"""Simulated elapsed time at pilot deadlines. No sleeping or client calls."""
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import block97
from timing97 import Attempt, LIMIT_NS


class Timing(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.timer = Attempt(lambda:self.now)

    def test_deadline(self):
        self.now = LIMIT_NS-1
        self.assertEqual(self.timer.check(),1e-9)
        self.now += 1
        with self.assertRaises(TimeoutError):
            self.timer.check()
        with self.assertRaises(RuntimeError):
            self.timer.finish()

    def test_only_wait_is_excluded(self):
        self.now = 200
        for reason in ("gate_a","tests","implementation","tests","gate_b"):
            with self.timer.operator(reason):
                self.now += LIMIT_NS
                with self.assertRaises(RuntimeError):
                    self.timer.check()
            self.now += 10
        result = self.timer.finish()
        self.assertEqual(result["elapsed_ns"],5*LIMIT_NS+250)
        self.assertEqual(result["active_ns"],250)
        self.assertEqual(result["operator_ns"]["tests"],2*LIMIT_NS)
        with self.assertRaises(RuntimeError):
            self.timer.check()

    def test_interrupted_wait(self):
        with self.assertRaises(InterruptedError),self.timer.operator("intake"):
            self.now += 42
            raise InterruptedError()
        self.assertEqual(self.timer.finish()["operator_ns"],{"intake":42})

    def test_bad_clock(self):
        self.now = -1
        with self.assertRaises(RuntimeError):
            self.timer.check()
        self.now = 10
        with self.assertRaises(RuntimeError):
            self.timer.check()

    def test_late_answer_discarded(self):
        def slow():
            self.now = LIMIT_NS
            return b"approval"
        with self.assertRaises(TimeoutError):
            self.timer.guarded(slow)()

    def test_expired_before_reservation_or_gate(self):
        for action in ("reserve","gate"):
            trial = block97.Trial(Path("/unused"),"01","light",Mock())
            trial.timer = Attempt(lambda:self.now)
            self.now += LIMIT_NS
            with patch.object(block97.subprocess,"run") as run, self.assertRaises(TimeoutError):
                if action == "reserve":
                    trial.step("reviewer",{}, {})
                else:
                    trial.call("event","approve",terminal=True)
            run.assert_not_called()
            trial.book.reserve.assert_not_called()

    def test_engine_timeout_clipped(self):
        trial = block97.Trial(Path("/unused"),"02","full",None)
        trial.timer = self.timer
        self.now = LIMIT_NS-500000000
        with patch.object(block97.subprocess,"run",return_value=Mock(returncode=0,stdout=b"{}")) as run:
            trial.call("evidence")
        self.assertEqual(run.call_args.kwargs["timeout"],0.5)
