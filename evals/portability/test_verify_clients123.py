"""Offline regression checks for the real-client evidence."""
import json
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from verify_clients123 import extract, verify, mentions


class Clients(unittest.TestCase):
    def setUp(self):
        self.data = json.loads((HERE / "clients123/linux-arm64.json").read_text())
        self.rows = self.data["rows"]

    def test_records(self):
        for path in (HERE / "clients123").glob("*.json"):
            with self.subTest(path=path):
                data = json.loads(path.read_text())
                verify(data)
                raw = ("time " + json.dumps(data)).encode()
                self.assertEqual(extract(raw)["rows"], data["rows"])
                with self.assertRaises(ValueError):
                    extract(raw + b"\n" + raw)

    def test_explicit_invocation(self):
        for name in ("linux-arm64", "linux-amd64-translated", "linux-x86_64"):
            data = json.loads((HERE / f"clients123/{name}.json").read_text())
            self.assertEqual(len(data["mentions"]), 2)
        with self.assertRaises(ValueError):
            mentions((HERE / "clients123/mentions-nested.jsonl").read_bytes())

    def test_wrong_profile(self):
        self.rows[2]["launched"]["two"]["sequence"] = 1
        with self.assertRaises(ValueError):
            verify(self.data)

    def test_guard_did_not_block(self):
        self.rows[1]["clients"]["claude"]["guard"] = False
        with self.assertRaises(ValueError):
            verify(self.data)

    def test_unrelated_skill(self):
        self.rows[0]["clients"]["codex"]["name"] = "other:deliver"
        with self.assertRaises(ValueError):
            verify(self.data)

    def test_no_rollback(self):
        self.rows[2]["sha256"] = self.rows[1]["sha256"]
        with self.assertRaises(ValueError):
            verify(self.data)


if __name__ == "__main__":
    unittest.main()
