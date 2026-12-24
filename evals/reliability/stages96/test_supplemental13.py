"""Offline regression tests for the supplemental comparison after control errors."""
from pathlib import Path
import tempfile
import unittest

from supplemental13 import b, recover, revised


class Control(unittest.TestCase):
    legacy = 'if verified:\n        finished = utc(evidence["completed_at"])\n        return finished\n'

    def test_only_completion_parsing_changes(self):
        source = self.legacy
        start='        finished = utc(evidence["completed_at"])'
        prefix, suffix = source.split(start)
        patched = revised(source)
        self.assertTrue(patched.startswith(prefix))
        self.assertTrue(patched.endswith(suffix))
        with self.assertRaises(ValueError):
            revised(patched)

    def test_reject_ambiguous_control(self):
        source = self.legacy
        with self.assertRaises(ValueError):
            revised(source+source)

    def test_no_advancement_from_gate_or_active_turn(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp)
            for status in ("gate_a","running","halted","complete"):
                state=dict(status=status)
                b.c.atomic(base/"state.json",state)
                with self.assertRaises(ValueError):
                    recover(base,"B")
                self.assertEqual(b.read(base/"state.json"),state)
