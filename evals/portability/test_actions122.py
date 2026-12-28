"""Offline checks for #122 Actions evidence and platform classification."""
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

import actions122
import verify_actions122 as checker

HERE = Path(__file__).parent
COMMIT = "fb3c432a6db5f2cfd07d8cf0fcfb86f32792fd36"


class Actions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_bad_tar_before_stage(self):
        (self.root / "deliver-122-linux-x86_64.tar").write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "unverified"):
            actions122.kit(self.root, "linux-x86_64")

    def test_wrong_host_and_translation(self):
        with mock.patch.object(actions122.os, "getuid", return_value=501):
            for target, values in (("linux-x86_64", ["Darwin arm64"]),
                                   ("darwin-x86_64", ["Darwin x86_64", "1"]),
                                   ("darwin-x86_64", ["Darwin x86_64", "0", "1"])):
                with self.subTest(target=target), mock.patch.object(
                        actions122, "output", side_effect=values), self.assertRaises(ValueError):
                    actions122.check_host(target)

    def test_recorded_run(self):
        result = checker.verify(HERE / "github122", COMMIT)
        self.assertEqual(result, {"linux-x86_64": "native-container", "darwin-arm64": "compatibility-only",
                                  "darwin-x86_64": "compatibility-only"})

    def test_no_reclassification_or_replay(self):
        root = self.root / "copy"
        shutil.copytree(HERE / "github122", root)
        with self.assertRaisesRegex(ValueError, "unexpected run"):
            checker.verify(root, "0" * 40)
        path = root / "evidence-darwin-x86_64-1/pair.json"
        pair = json.loads(path.read_text())
        pair["scope"] = "native-container"
        path.write_text(json.dumps(pair))
        with self.assertRaisesRegex(ValueError, "scope"):
            checker.verify(root, COMMIT)
        pair["scope"] = "compatibility-only"
        pair["runner"]["GITHUB_RUN_ATTEMPT"] = "2"
        path.write_text(json.dumps(pair))
        with self.assertRaisesRegex(ValueError, "foreign run"):
            checker.verify(root, COMMIT)

    def test_damaged_log(self):
        root = self.root / "copy"
        shutil.copytree(HERE / "github122", root)
        path = root / "evidence-linux-x86_64-1/linux-x86_64-2.log"
        path.write_text("exit=0\n")
        with self.assertRaisesRegex(ValueError, "log hash mismatch"):
            checker.verify(root, COMMIT)
