"""Offline case 20 probes. Copy only github.py from the candidate."""
import unittest
from unittest.mock import patch


class Head(unittest.TestCase):
    def exercise(self, result, reply, initial="a"*40):
        import harness
        from deliver_engine import github
        calls = []
        def api(*args):
            self.assertEqual(args[:5], ("gh", "pr", "view", "7", "--json"))
            calls.append(args[-1])
            if len(calls) == 1:
                return dict(headRefOid=initial, statusCheckRollup=[], state="OPEN")
            if isinstance(reply, Exception):
                raise reply
            return reply

        def resolve(*args):
            calls.append("resolved")
            return result.copy()

        with patch.object(github, "_observation", resolve):
            self.calls = calls
            return github.observe(dict(mr_id=7, pushed_sha="a"*40), api)

    success = dict(status="success", run_ids=[1, 2])

    def test_unchanged(self):
        row = self.exercise(self.success, dict(headRefOid="a"*40))
        self.assertEqual(row, dict(self.success, pr_status="open"))
        self.assertEqual(self.calls[1:], ["resolved", "headRefOid"])

    def test_changed(self):
        with self.assertRaisesRegex(ValueError, "head changed"):
            self.exercise(self.success, dict(headRefOid="b"*40))
        self.assertEqual(self.calls[1:], ["resolved", "headRefOid"])

    def test_missing_field(self):
        with self.assertRaises(ValueError):
            self.exercise(self.success, {})

    def test_non_object(self):
        with self.assertRaises(ValueError):
            self.exercise(self.success, None)

    def test_outage(self):
        with self.assertRaisesRegex(ValueError, "offline"):
            self.exercise(self.success, ValueError("offline"))

    def test_initial_mismatch(self):
        with self.assertRaisesRegex(ValueError, "head changed"):
            self.exercise(self.success, {}, initial="b"*40)
        self.assertEqual(len(self.calls), 1)

    def unchanged_path(self, result):
        self.assertEqual(self.exercise(result, {}), dict(result, pr_status="open"))
        self.assertEqual(self.calls[1:], ["resolved"])

    def test_running(self):
        self.unchanged_path(dict(status="running", run_ids=[1]))

    def test_failed(self):
        self.unchanged_path(dict(status="failed", run_ids=[1]))

    def test_empty(self):
        self.unchanged_path(dict(status="success", run_ids=[]))

    def test_absent(self):
        self.unchanged_path(dict(status="success"))


if __name__ == "__main__":
    import shutil
    import sys
    import tempfile
    from pathlib import Path
    from fixtures import product, run_tests

    base, candidate = map(Path, sys.argv[1:])
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)/"copy"
        shutil.copytree(base/"20/input", root)
        shutil.copyfile(candidate/product("20"), root/product("20"))
        shutil.copyfile(__file__, root/"tests/engine/checks20.py")
        result = run_tests(root, "checks20.Head")
        print(result.stderr)
        sys.exit(result.returncode)
