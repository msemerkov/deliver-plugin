"""Small deterministic tests of the #123 admission calculations."""
import unittest
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from report123 import HERE, main
from report123 import ORDER, STEPS, check_rows, verdict, evidence, verify, X86
from operations123 import noisy


def fixture(operation="state"):
    rows = []
    for n in range(20):
        for v in ORDER[::(-1)**n]:
            r = dict(pair=n, variant=v, reply="1"*64, ms=100, rss_mib=1)
            if operation == "gate_b":
                r.update(parts={s: dict(ms=20, rss_mib=1) for s in STEPS},
                         outcome="gate_b/waiting/4")
            rows.append(r)
    return dict(operation=operation, rows=rows)


class Contract(unittest.TestCase):
    def test_p95(self):
        doc = fixture()
        doc["rows"][1]["ms"] = 200
        doc["rows"][4]["ms"] = 105
        self.assertEqual(verdict(check_rows(doc)["state"]), "в допуске")
        doc["rows"][4]["ms"] = 105.001
        self.assertEqual(verdict(check_rows(doc)["state"]), "выше порога")

    def test_control(self):
        doc = fixture()
        for row in doc["rows"]:
            if row["variant"] == "control":
                row["ms"] = 95
        self.assertTrue(noisy(doc["rows"]))
        self.assertEqual(verdict(check_rows(doc)["state"]), "шум")

    def test_incomplete_or_reordered(self):
        doc = fixture()
        doc["rows"][3]["variant"] = "python"
        with self.assertRaises(ValueError):
            check_rows(doc)
        doc["rows"].pop()
        with self.assertRaises(ValueError):
            check_rows(doc)

    def test_resume_matches_within_each_block(self):
        doc = fixture("resume")
        for r in doc["rows"][:3]:
            r["reply"] = "2"*64
        check_rows(doc)
        doc["rows"][3]["reply"] = "2"*64
        with self.assertRaises(ValueError):
            check_rows(doc)

    def test_green_separate(self):
        doc = fixture("gate_b")
        for row in doc["rows"]:
            if row["variant"] == "control":
                row["parts"]["green"]["ms"] += 2
                row["ms"] += 2
        trial = check_rows(doc)
        self.assertFalse(noisy(doc["rows"]))
        self.assertTrue(noisy(doc["rows"], "green"))
        self.assertEqual(verdict(trial["green"]), "шум")
        doc["rows"][0]["ms"] -= 1
        with self.assertRaises(ValueError):
            check_rows(doc)

    def test_x86_requires_native_report(self):
        for name, arch in (("macos", "Darwin-arm64"), ("linux", "Linux-aarch64"),
                           ("linux", "Darwin-x86_64")):
            with self.assertRaisesRegex(ValueError, "wrong target"):
                verify(name, [{"target": arch}], {}, X86)

    def test_different_contract_build(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for ext in ("txt", "jsonl"):
                path = HERE / "x86_123" / f"macos.{ext}"
                (root / path.name).write_bytes(path.read_bytes())
            (root / "macos-contract.json").write_text(json.dumps(
                dict(host="Darwin x86_64", binary_sha256="0"*64)))
            with self.assertRaisesRegex(ValueError, "builds differ"):
                main(root, "x86_64")

    def test_requires_contract(self):
        with self.assertRaises(ValueError):
            evidence(["Ran 6 tests in 1.0s", "OK"])


if __name__ == "__main__":
    unittest.main()
