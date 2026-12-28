"""Offline checks for #122. Synthetic logs never enter the native results."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

import collect122
import replay122

HERE = Path(__file__).parent


class Admission(unittest.TestCase):
    def test_recorded_events(self):
        cases = json.loads((HERE / "stop122.json").read_text())["cases"]
        path = ".agents/deliver/reports/valid.json"
        self.assertEqual(len(cases), 10)
        self.assertEqual({k for k, v in cases.items() if replay122.eligible(v, path)},
                         {"valid", "corrected"})
        row = cases["valid"]
        self.assertFalse(replay122.eligible(row, "elsewhere"))
        for key in ("final_rejection", "hook_exit", "independent_validator_exit",
                    "stop_hook_active", "reviewer_calls", "parent_received", "client_exit"):
            self.assertFalse(replay122.eligible({**row, key: None}, path), key)


class Native(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.inventory = {}
        sums = (HERE / "native122.sha256").read_text().splitlines()
        for target, platform in collect122.TARGETS.items():
            digest = next(s.split()[0] for s in sums if target in s)
            isolation = "mac-sandbox" if target.startswith("darwin") else "local-docker-none"
            self.inventory[target] = dict(physical=platform, clean_offline_native=True,
                                          image="sample", instances=["a", "b"])
            log = json.loads((HERE / "results122.json").read_text())["amd64"]["log"][1:]
            for n, instance in enumerate("ab", 1):
                (self.root / f"{target}-{n}.log").write_text("\n".join([
                    f"target={target} instance={instance} image=sample", f"host={platform}",
                    f"sha256={digest}", f"isolation={isolation}",
                    f"expected={platform} actual={platform} uid=501",
                    f"{platform} uid=501", *log, "exit=0", ""]))

    def test_pair_per_target(self):
        self.assertTrue(all(v["ok"] for v in collect122.collect(self.root, self.inventory).values()))
        self.inventory["linux-x86_64"]["physical"] = "Darwin arm64"
        self.inventory["darwin-x86_64"]["instances"] = ["a", "a"]
        self.inventory["darwin-arm64"]["clean_offline_native"] = False
        self.assertFalse(any(v["ok"] for v in collect122.collect(self.root, self.inventory).values()))

    def test_failed_or_reused_log(self):
        target = "linux-x86_64"
        log = self.root / (target + "-2.log")
        raw = log.read_text()
        log.unlink()
        self.assertFalse(collect122.collect(self.root, self.inventory)[target]["ok"])
        for bad in ("instance=b", "actual=", "uid=501", "sha256=", "isolation=", "exit=0",
                    "rollback preserved revision 1", "continued to review after rollback"):
            log.write_text(raw.replace(bad, "invalid"))
            self.assertFalse(collect122.collect(self.root, self.inventory)[target]["ok"], bad)

    def test_runner_rejects_bad_archive_or_platform_before_unpack(self):
        import platform
        target = {"Darwin arm64": "darwin-arm64", "Linux x86_64": "linux-x86_64",
                  "Darwin x86_64": "darwin-x86_64"}.get(platform.system()+" "+platform.machine(),
                                                      "linux-x86_64")
        log = self.root / "probe"
        result = subprocess.run(["/bin/bash", HERE / "run-native122.sh", target,
                                 HERE / "native122.sha256", "a", "sample", log])
        self.assertEqual(result.returncode, 4)
        self.assertTrue(log.read_text().endswith("exit=4\n"))
