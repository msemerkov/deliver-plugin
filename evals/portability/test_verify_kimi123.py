"""Offline regression tests for checking native Kimi and recovery job logs."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_kimi123 import TESTS, extract


class Evidence(unittest.TestCase):
    def setUp(self):
        self.commit = "d" * 40
        lines = [self.commit, "Linux x86_64", "x64", "2.11.0",
                 "a" * 64 + "  engine-rs/target/debug/deliver-engine",
                 "b" * 64 + "  engine-rs/target/release/deliver-engine",
                 "c" * 64 + "  updater-rs/target/release/deliver-update",
                 "linux-x64 node " + "e" * 64,
                 "f" * 64 + "  /tmp/client/package/dist/main.mjs"]
        for suite, names in TESTS.items():
            lines.extend(f"test_{name} (__main__.{suite}.test_{name}) ... ok" for name in sorted(names))
        for count in (26, 5, 12):
            lines.extend([f"Ran {count} tests in 0.9s", "OK"])
        self.raw = "\n".join(lines).encode()

    def test_complete(self):
        result = extract(self.raw, "Linux", self.commit)
        self.assertEqual(sum(map(len, result["tests"].values())), 43)

    def test_reject_incomplete_or_wrong_run(self):
        for old, new in [(b"recovered_main", b"main"), (b"loss_before_green", b"skipped"),
                         (b"Linux x86_64", b"Linux arm64"), (b"a"*64, b"b"*64),
                         (b"OK", b"OK (skipped=1)"), (self.commit.encode(), b"wrong")]:
            with self.subTest(old=old), self.assertRaises(ValueError):
                extract(self.raw.replace(old, new), "Linux", self.commit)


if __name__ == "__main__":
    unittest.main()
