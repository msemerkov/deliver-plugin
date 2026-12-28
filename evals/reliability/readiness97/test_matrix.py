import itertools
import unittest
from unittest.mock import patch

import matrix
import verify97


class Readiness(unittest.TestCase):
    def setUp(self):
        self.data = matrix.load()

    def test_published_snapshot(self):
        text = matrix.render(self.data)
        self.assertEqual(text, (matrix.HERE / "matrix.md").read_text())
        rows = [[s.strip() for s in line.strip("|").split("|")]
                for line in text.splitlines() if line.startswith("| ")][1:]
        self.assertEqual(len(rows), 16)
        self.assertEqual({(r[0], r[2]) for r in rows}, set(itertools.product(
            ("Claude Code", "Codex CLI", "Kimi Code", "Antigravity"),
            ("light", "spec", "contract-first", "prototype-first"))))
        self.assertTrue(all(r[-2:] == ["вручную", "эксперимент"] for r in rows))
        self.assertEqual({(r[0], r[2]) for r in rows if r[5] != "не проверен"},
                         {("Claude Code", "light"), ("Codex CLI", "light"), ("Codex CLI", "spec")})

    def test_personal_evidence(self):
        for index, key, value in [(0, "steps", ["done"]), (0, "writes", ["commit", "push"]),
                                  (1, "approval", "pty"), (1, "isolated_tests", {"green": 0})]:
            with self.subTest(key=key):
                rows = verify97.personal()
                rows[index][key] = value
                with self.assertRaises(ValueError):
                    verify97.verify_isolated(rows, verify97.load(), interactive=True, redacted=True)
        rows = verify97.personal()
        red = rows[1]["imports"]["red"]
        red["approval"] = red.pop("approval_sha256")[:24]
        with self.assertRaises(ValueError):
            verify97.verify_isolated(rows, verify97.load(), interactive=True, redacted=True)

    def test_invalid_codex_evidence(self):
        for index, key, value in [(0, "engine", "unverified"), (2, "model", "accepted"),
                                  (4, "duplicate", "recorded"), (6, "active_pin", 1),
                                  (7, "writes", ["commit", "push", "push", "request"]),
                                  (7, "run_ids", []), (8, "shared_tmp", False)]:
            with self.subTest(key=key):
                rows = verify97.load()
                rows[index][key] = value
                with self.assertRaises(ValueError):
                    verify97.verify(rows, "codex-cli 0.180.0")

    def test_missing_privilege_limit(self):
        rows = verify97.load()
        rows[-1]["profiles"]["limited"]["log"] = "denied"
        with self.assertRaisesRegex(ValueError, "write evidence"):
            verify97.verify(rows, "codex-cli 0.180.0")

    def test_version_split(self):
        self.data["platforms"]["macos-15"]["cycle"]["versions"]["codex"] = "other"
        with self.assertRaisesRegex(ValueError, "separate platform"):
            matrix.render(self.data)

    def test_lost_rollback(self):
        self.data["platforms"]["ubuntu-24.04"]["cycle"]["rows"][-1]["steps"] = ["gate_b"]
        with self.assertRaisesRegex(ValueError, "rollback"):
            matrix.render(self.data)


class Full(unittest.TestCase):
    def test_invalid_full(self):
        for index, key, value in [(0, "active_pin", 1), (1, "checks", 21), (1, "requests", 23),
                                  (1, "covered", []), (1, "reviewers", []), (1, "gates", {}),
                                  (1, "missing_report", "accepted"), (1, "wrong_gate_a", "accepted"),
                                  (2, "isolated_tests", {"green": 0})]:
            with self.subTest(key=key):
                rows = verify97.full()
                rows[index][key] = value
                with self.assertRaises(ValueError):
                    verify97.verify_full(rows, verify97.load())


class Block(unittest.TestCase):
    def test_route_scope(self):
        rows = [[s.strip() for s in line.strip("|").split("|")]
                for line in matrix.render(matrix.load()).splitlines() if line.startswith("| Codex CLI")]
        self.assertEqual([r[2] for r in rows if "block1/" in r[5]], ["light", "spec"])
        for row in rows[2:]:
            self.assertEqual(row[4], matrix.HOSTS["codex"][1])

    def test_trace(self):
        raw, rows = verify97.block_evidence()
        with self.assertRaises(ValueError):
            verify97.verify_block(raw + b"\n", rows, verify97.load()[0])

    def test_build(self):
        for key in ("version", "cli", "engine"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                verify97.verify_block(*verify97.block_evidence(), dict(verify97.load()[0], **{key: "other"}))

    def test_missing_or_reordered_faults(self):
        raw, rows = verify97.block_evidence()
        for bad in (rows[:-1], rows[:1] + rows[:0:-1], rows[:-1] + rows[-2:-1]):
            with self.assertRaises(ValueError):
                verify97.verify_block(raw, bad, verify97.load()[0])

    def test_reject_incomplete_hold_or_double_admission(self):
        for index, key, value in [(1, "admitted", 1), (2, "stopped", 1), (3, "admitted", 2),
                                  (4, "reserved", 0), (5, "pending", None), (7, "posts", 2)]:
            raw, rows = verify97.block_evidence()
            rows[index][key] = value
            with self.subTest(key=key), patch.object(verify97, "block_evidence", return_value=(raw, rows)):
                with self.assertRaises(ValueError):
                    matrix.render(matrix.load())

    def test_accounting(self):
        for key, value in [("minimum", True), ("minimum", 0), ("minimum", 100000),
                           ("maximum", 160737), ("checks", 35), ("tokens", -1),
                           ("offline", False), ("protocol_sha256", "other")]:
            raw, rows = verify97.block_evidence()
            rows[0][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                verify97.verify_block(raw, rows, verify97.load()[0])


if __name__ == "__main__":
    unittest.main()
