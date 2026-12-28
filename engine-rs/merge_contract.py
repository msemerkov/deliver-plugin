"""Differential replay of the standalone merger against the installed Python CLI."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_fixture import usage
from context_contract import ROOT, RUST
from deliver_engine import review_schema

PY = ROOT / "bin/merge-review-reports.sh"
MERGE = "merge-review-reports"
CODE = "deliver-code-reviewer"
CORRECT = "deliver-correctness-reviewer"


def issue(source=CODE, **fields):
    value = dict(
        id=source,
        source=source,
        summary="Не учтён часовой пояс",
        owner="tester",
        rule="Correctness",
        fix="сохранить зону",
        location="./src/main.py:40",
        severity="MINOR",
    )
    value.update(fields)
    return value


def report(*items, **fields):
    verdict = "OBJECTIONS" if any(item["severity"] != "MINOR" for item in items) else "NO_OBJECTIONS"
    return dict(issues=list(items), verdict=verdict, **fields)


class Merge(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.out = self.root / "new folder/merged.json"

    def run_cli(self, rust, *args):
        cmd = [RUST, MERGE] if rust else ["/bin/bash", PY]
        return subprocess.run(
            [*cmd, *args],
            cwd=self.root,
            env=dict(os.environ, PATH="/nonexistent") if rust else None,
            capture_output=True,
            timeout=10,
        )

    def inputs(self, docs):
        names = []
        for i, doc in enumerate(docs):
            name = f"./вход {i}.json"
            (self.root / name).write_text(json.dumps(doc, ensure_ascii=False))
            names.append(name)
        return names

    def compare(self, *docs):
        names = self.inputs(docs)
        before = [(self.root / name).read_bytes() for name in names]

        def capture(rust):
            self.out.unlink(missing_ok=True)
            p = self.run_cli(rust, self.out, *names)
            self.assertEqual((p.returncode, p.stdout, p.stderr), (0, b"", b""))
            self.assertEqual(before, [(self.root / name).read_bytes() for name in names])
            merged = review_schema.read_report(self.out)
            self.assertRegex(merged.pop("created_at"), r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
            return merged

        expected = capture(False)
        actual = capture(True)
        self.assertEqual(actual, expected)
        return actual

    def test_metadata(self):
        merged = self.compare(
            report(reviewer="", positive_notes=["", "OK", "OK"]),
            report(reviewer="A"),
            report(reviewer="A", diff_base="origin/main", positive_notes=["OK", "отлично"]),
        )
        self.assertEqual(merged["merged_from"], ["./вход 0.json", "A"])
        self.assertEqual(merged["positive_notes"], ["OK", "отлично"])
        self.assertEqual(merged["diff_base"], "origin/main")
        self.assertEqual(merged["verdict"], "NO_OBJECTIONS")
        self.assertNotIn("diff_base", self.compare(report()))
        self.assertEqual(self.compare(report(diff_base=""))["diff_base"], "")

    def test_priority_and_source_order(self):
        low = issue(confidence="CONFIRMED")
        high = issue(
            CORRECT,
            confidence="CONFIRMED",
            severity="BLOCKER",
            fix="",
            summary="не учтён часовой пояс клиента.",
            location="/checkout/src/main.py:43:2",
            extra={"field": 42},
        )
        for a, b in [(low, high), (high, low)]:
            merged = self.compare(report(a, reviewer=a["source"]), report(b, reviewer=b["source"]))
            (item,) = merged["issues"]
            self.assertEqual(item["id"], CORRECT)
            self.assertEqual(item["extra"], high["extra"])
            self.assertEqual(item["fix"], low["fix"])
            self.assertEqual(item["sources"], [a["source"], b["source"]])
            self.assertEqual(item["source"], a["source"] + "+" + b["source"])
            self.assertEqual(merged["verdict"], "OBJECTIONS")

    def test_confidence_tie_and_empty_sources(self):
        a, b, c = (
            issue("a", confidence="PLAUSIBLE"),
            issue("b", confidence="CONFIRMED"),
            issue("c", confidence="CONFIRMED", sources=[]),
        )
        (item,) = self.compare(report(a, b, c))["issues"]
        self.assertEqual((item["id"], item["sources"]), ("b", ["a", "b", "c"]))

    def test_remerge(self):
        original = self.compare(report(issue("a")), report(issue("b")))
        repeated = self.compare(
            original, report(issue("b+c", sources=["b", "c", "a"]), issue("c")), original
        )
        (item,) = repeated["issues"]
        self.assertEqual(item["sources"], ["a", "b", "c"])
        self.assertEqual(item["source"], "a+b+c")
        self.assertEqual(repeated["merged_from"], ["deliver-merged-review", "./вход 1.json"])

    def test_distinct(self):
        cases = [
            dict(owner="implementer"),
            dict(location="src/main.py:44"),
            dict(location="main.py:40"),
            dict(location="/other/not-src/main.py:40"),
            dict(summary="Повторная запись при сбое"),
            dict(summary="Учтён часовой пояс"),
            dict(summary="Не учтён часовой пояс 2"),
            dict(summary="Не учтён часовой пояс для клиента"),
            dict(summary="Не учтён часовой пояс!"),
        ]
        for fields in cases:
            with self.subTest(fields=fields):
                items = self.compare(report(issue()), report(issue("b", fix="other", **fields)))[
                    "issues"
                ]
                self.assertEqual([x["fix"] for x in items], ["сохранить зону", "other"])

    def test_tokens(self):
        for a, b, count in [
            ("x <= y", "x < y", 2),
            ("x != y", "x == y", 2),
            ("...", "...", 2),
            ("No retry", "no retry allowed", 2),
            ("Straße lacks test coverage", "STRASSE lacks test coverage...", 1),
            ("Не учтён часовой пояс", "не учтён часовой пояс клиента", 1),
        ]:
            with self.subTest(a=a, b=b):
                self.assertEqual(
                    len(self.compare(report(issue(summary=a), issue("b", summary=b)))["issues"]), count
                )

    def test_locations(self):
        for a, b, count in [
            ("", "", 2),
            ("src", "src", 1),
            ("src", "src:1", 2),
            ("/a/src:1", "/b/src:1", 2),
            ("././src:10-18:3", "src:13", 1),
            ("src:90:1", "src:94:1", 2),
            ("src:١٠", "src:12", 1),
            ("src:18446744073709551616", "src:18446744073709551617", 1),
        ]:
            with self.subTest(a=a, b=b):
                self.assertEqual(
                    len(self.compare(report(issue(location=a), issue("b", location=b)))["issues"]), count
                )

    def test_first_matching_group(self):
        rows = [issue(str(i), location=f"a:{i}") for i in [1, 7, 4]]
        self.assertEqual(
            [i["sources"] for i in self.compare(report(*rows))["issues"]], [["1", "4"], ["7"]]
        )

    def test_errors(self):
        names = self.inputs([report(), report(diff_base="main"), report(diff_base="other")])
        for args in [[], [self.out], [self.out, *names], [self.out, names[0], "missing.json"]]:
            p = self.run_cli(False, *args)
            r = self.run_cli(True, *args)
            self.assertEqual((p.returncode, r.returncode), (1, 1))
            self.assertEqual(usage(p.stderr, MERGE), r.stderr)
            self.assertFalse(self.out.parent.exists())
        self.out.parent.mkdir()
        for bad in (None, b"{}", b"{", b'{"issues":[false],"issues":[],"verdict":"NO_OBJECTIONS"}'):
            self.out.write_bytes(b"sentinel")
            if bad is not None:
                (self.root / names[-1]).write_bytes(bad)
            result = self.run_cli(True, self.out, *names)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(self.out.read_bytes(), b"sentinel")
            self.assertEqual(list(self.out.parent.iterdir()), [self.out])

    def test_bare_output_and_in_place(self):
        (name,) = self.inputs([report(issue())])
        self.assertEqual(self.run_cli(True, "merged.json", name).returncode, 0)
        self.assertEqual(self.run_cli(True, "merged.json", "merged.json", name).returncode, 0)
        merged = review_schema.read_report(self.root / "merged.json")
        self.assertEqual(merged["issues"][0]["sources"], [CODE])

    def test_symlinks(self):
        (name,) = self.inputs([report()])
        self.out.parent.mkdir()
        self.out.symlink_to(self.root / name)
        before = (self.root / name).read_bytes()
        self.assertEqual(self.run_cli(True, self.out, name).returncode, 1)
        self.assertTrue(self.out.is_symlink())
        self.assertEqual((self.root / name).read_bytes(), before)
        self.assertEqual(self.run_cli(True, "dest.json", self.out).returncode, 1)
        self.assertFalse((self.root / "dest.json").exists())
        alias = self.root / "alias"
        alias.symlink_to(self.out.parent, target_is_directory=True)
        self.assertEqual(self.run_cli(True, alias / "new.json", name).returncode, 1)
        self.assertFalse((self.out.parent / "new.json").exists())


if __name__ == "__main__":
    unittest.main()
