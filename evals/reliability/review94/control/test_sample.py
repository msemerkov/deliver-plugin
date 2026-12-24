"""Offline checks for the sample. No reviewer sessions or private logs."""
import itertools
from pathlib import Path
import subprocess
import tempfile
import unittest

from cases import CASES
import prepare


class Sample(unittest.TestCase):
    def test_mix_and_budget(self):
        data = prepare.frozen()
        self.assertEqual(len([c for c in CASES if not c.faults]), 3)
        self.assertEqual(sum(len(c.faults) for c in CASES), 12)
        spent = 0
        for block, stop in enumerate(data["stops"], 1):
            trials = [r for r in data["plan"] if r["block"] == block]
            self.assertCountEqual([data["cases"][r["key"]]["size"] for r in trials], "SML")
            self.assertCountEqual([r["order"][0] for r in trials], prepare.ROLES)
            for r in trials:
                self.assertCountEqual(r["order"], prepare.ROLES)
                spent += len(r["order"])*r["cap_per_session"]
            self.assertEqual(spent, stop)
        self.assertEqual(data["limit"]-spent, 800_000)

    def test_repairs_are_independent(self):
        for case in CASES:
            entry = prepare.entry(case)
            for order in itertools.permutations(entry["faults"]):
                files = prepare.snapshot(case, case.faults)
                for i, patch in enumerate(order):
                    name = patch["file"]
                    self.assertEqual(files[name].count(patch["replace"]), 1, case.key)
                    files[name] = files[name].replace(patch["replace"], patch["fix"])
                    if not i:
                        self.assertEqual(prepare.sha(files), patch["after_fix"])
                self.assertEqual(prepare.sha(files), entry["reference"])

    def test_packets(self):
        with tempfile.TemporaryDirectory() as tmp:
            for case in CASES:
                dest = Path(tmp)/case.key
                with self.subTest(case=case.key):
                    prepare.export(case.key, dest)
                    def git(*args, **kwargs):
                        return subprocess.check_output(["git", *args], cwd=dest, **kwargs)
                    base = prepare.snapshot(case)
                    files = prepare.snapshot(case, case.faults)
                    self.assertEqual(git("remote"), b"")
                    self.assertEqual(git("rev-list", "--all", "--count"), b"1\n")
                    self.assertEqual(set(git("ls-tree", "--name-only", "HEAD").decode().splitlines()), set(base))
                    for file, text in base.items():
                        self.assertEqual(git("show", "HEAD:"+file).decode(), text)
                    changed = {p for p in files if base.get(p) != files[p]}
                    self.assertEqual(set(git("diff", "--name-only", "HEAD").decode().splitlines()), changed)
                    self.assertFalse(any(f.is_symlink() for f in dest.rglob("*")))
                    self.assertFalse((dest/".git/objects/info/alternates").exists())
                    # Only the base and empty intent-to-add blobs may be in the object database.
                    allowed = {git("rev-parse", "HEAD:"+p).strip() for p in base}
                    allowed.add(git("hash-object", "--stdin", input=b"").strip())
                    for line in git("cat-file", "--batch-all-objects", "--batch-check").splitlines():
                        oid, kind, _ = line.split()
                        if kind == b"blob":
                            self.assertIn(oid, allowed)
                    with self.assertRaises(FileExistsError):
                        prepare.export(case.key, dest)

    def test_source_repo_is_not_an_export_destination(self):
        with self.assertRaisesRegex(ValueError, "outside source"):
            prepare.export("elm", Path(__file__).parent/"unsafe")


if __name__ == "__main__":
    unittest.main()
