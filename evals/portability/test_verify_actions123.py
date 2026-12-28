"""Offline checks of evidence extraction. No GitHub credentials needed."""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_actions123 import check_series, verify, verify_update, workflows, verify_release

HERE = Path(__file__).resolve().parent


class Evidence(unittest.TestCase):
    def setUp(self):
        self.report = json.loads((HERE / "github123/160289199973.json").read_bytes())
        self.series = self.report["next"][0]

    def test_summary(self):
        for path in [HERE / "local123.json", *(HERE / "github123").glob("*.json")]:
            for series in json.loads(path.read_bytes())["next"]:
                check_series(series)

    def test_updater_retry(self):
        names = ["test_interrupted_release_move", "test_unrelated_move_cannot_repair_permissions"]
        names.extend(f"test_{i}" for i in range(21))
        host = "Darwin x86_64"
        cases = [f"{n} (__main__.Update.{n}) ... ok" for n in names]
        raw = "\n".join([host, *cases, "Ran 23 tests in 10.1s", "OK"]).encode()
        self.assertEqual(verify_update(raw, host)["passed"], 23)
        boot = [f"test_bootstrap{s} (__main__.Update.test_bootstrap{s}) ... ok"
                for s in ("", "_bad_inputs", "_no_overwrite")]
        fresh = "\n".join([host, *cases, *boot, "Ran 26 tests in 10.1s", "OK"]).encode()
        self.assertEqual(verify_update(fresh, host)["passed"], 26)
        with self.assertRaises(ValueError):
            verify_update(fresh.replace(boot[0].encode(), b""), host)
        for bad in (raw.replace(b"x86_64", b"arm64"), raw.replace(b"OK", b"FAILED"),
                    raw.replace(cases[0].encode(), cases[1].encode())):
            with self.assertRaises(ValueError):
                verify_update(bad, host)

    def workflow_names(self):
        names = ["test_operator", "test_migrate"] + [
            f"test_{route}_{order}"
            for route in ("light", "spec", "contract_first", "prototype_first")
            for order in ("tests_first", "code_first")
        ]
        return names

    def test_workflows(self):
        names = self.workflow_names()
        lines = [f"{n} (__main__.Positive.{n}) ... ok" for n in names]
        self.assertEqual(workflows(lines), sorted(names))
        with self.assertRaises(ValueError):
            workflows(lines[:-1] + lines[:1])

    def test_release_log(self):
        host = "Linux x86_64"
        expected = json.loads((HERE / "native123.json").read_text())["per_platform"]["legacy_compat"]
        lines = [host, "a"*64 + "  engine-rs/target/release/deliver-engine"]
        lines.extend(["test result: ok. 7 passed; 0 failed; 5 ignored"]*2)
        lines.extend(json.dumps(p) for p in self.report["path"])
        for n in [10, 6, 3, 1, *expected["suites_passed"].values(), 23, 2]:
            lines.extend([f"Ran {n} tests in 0.1s", "OK"])
        for n in self.workflow_names():
            lines.append(f"{n} (__main__.Positive.{n}) ... ok")
        for forge in ("github", "gitlab"):
            lines.append(f"test_{forge} (__main__.Receipts.test_{forge}) ... ok")
        raw = "\n".join(lines).encode()
        self.assertEqual(verify_release(raw, host)["differential"], 513)
        for bad in (raw.replace(b"x86_64", b"aarch64"), raw.replace(b"23 tests", b"21 tests"),
                    raw.replace(b"test_gitlab", b"other"), raw.replace(b"OK", b"FAILED")):
            with self.assertRaises(ValueError):
                verify_release(bad, host)

    def test_incomplete(self):
        self.series["rows"].pop()
        with self.assertRaises(ValueError):
            check_series(self.series)
        with self.assertRaises(ValueError):
            verify(b"OK")

    def test_order(self):
        self.series["rows"].reverse()
        with self.assertRaises(ValueError):
            check_series(self.series)

    def test_threshold(self):
        self.series["noisy"] = not self.series["noisy"]
        with self.assertRaises(ValueError):
            check_series(self.series)

    def test_p95(self):
        self.series["ms"]["rust"]["p95"] = 0
        with self.assertRaises(ValueError):
            check_series(self.series)


if __name__ == "__main__":
    unittest.main()
