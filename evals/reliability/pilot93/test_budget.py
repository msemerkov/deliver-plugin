import json
from pathlib import Path
import tempfile
import unittest
from budget import ledger, admit


class Budget(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "main.jsonl"
        self.child = Path(tmp.name) / "worker.jsonl"

    def record(self, name, response, cached=6):
        return json.dumps(dict(type="token_usage_record", payload=dict(
            response_id=response, thread_id=name, root_turn_id="pilot",
            turn_id="pilot" if name == "main" else "nested",
            usage=dict(input_tokens=10, cached_input_tokens=cached,
                       output_tokens=2, total_tokens=12)))) + "\n"

    def test_limit(self):
        row = self.record("main", "a")
        self.root.write_text(row + row)
        self.child.write_text(row + self.record("worker", "b"))
        data = ledger([self.root, self.child], "pilot")
        self.assertEqual(data, {"main": [4, 6, 2], "worker": [4, 6, 2]})
        self.assertEqual(admit(data, 3, 30, 2), (24, True))
        self.assertEqual(admit(data, 4, 30, 2), (24, False))
        self.assertEqual(admit(data, 5, 30, 2), (24, False))

    def test_faults(self):
        for rows in ("", self.record("main","a",11),
                     self.record("main","a")+self.record("main","a",5),
                     '{"type":"token_usage_record"'):
            self.root.write_text(rows)
            with self.assertRaises(ValueError):
                ledger([self.root], "pilot")

    def test_session(self):
        from budget import session
        base = self.root.parent
        state = base / "checkpoint"
        first, second = base / "01", base / "02"
        first.mkdir()
        second.mkdir()
        main = first / "log-main.jsonl"
        main.write_text(self.record("main", "a"))
        self.assertEqual(session(base, "main", state), {"main": [4, 6, 2]})
        (second / main.name).write_text(self.record("main", "b").replace("pilot", "next"))
        worker = second / "log-worker.jsonl"
        worker.write_text(self.record("worker", "c") * 2)
        (second / "log-review.jsonl").write_text(
            self.record("review", "d").replace("nested", "deep"))
        self.assertEqual(session(base, "main", state, ["worker", "review"]),
                         {"main": [8, 12, 4], "worker": [4, 6, 2], "review": [4, 6, 2]})
        with self.assertRaises(ValueError):
            session(base, "main", state, ["absent"])
        worker.write_text(self.record("worker", "new"))
        with self.assertRaises(ValueError):
            session(base, "main", state)
