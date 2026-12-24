"""Offline exercises of the packaged runner and the real Deliver event path."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from xml.etree import ElementTree as ET

import control as c
import host

TARGET = "test_regression93.Regression.test_target"
PATH = "tests/engine/test_regression93.py"
MARKER = "regression 93"
SUITE = '''import unittest
from test_metrics import metrics, sample

class Regression(unittest.TestCase):
    def value(self):
        state = sample("trial")
        event = state["journal"][1]
        event.update(type="published", source="operator")
        state["journal"].append(dict(event))
        return metrics.project(state)["recorded_interventions"]

    def test_target(self):
        with self.subTest(case="duplicate"):
            self.assertEqual(self.value(), 1, "regression 93")

    def test_other(self):
        self.assertEqual(self.value(), 1)
'''


class Phases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.seed = Path(tmp.name).resolve()/"seed"
        c.command(cls.seed, "init")

    def prepare(self, name="14-light"):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()/"trial"
        shutil.copytree(self.seed, self.base)
        self.repo = self.base/"runs"/name
        shutil.copytree(self.base/"14/input", self.repo)
        self.env = dict(PATH=os.environ["PATH"], HOME=str(self.base), GIT_CONFIG_NOSYSTEM="1",
                        GIT_ALLOW_PROTOCOL="file", DELIVER_TEST_PHASE="spoof", DELIVER_TEST_ID="wrong")
        self.work = self.repo
        self.call("git", "init", "-q", "-b", "main")
        self.call("git", "add", ".")
        self.call("git", "-c", "user.name=Test", "-c", "user.email=t@example.invalid",
                  "commit", "-qm", "seed")
        self.plugin = host.runtime(self.base, name)
        self.plugin.parent.mkdir(parents=True)
        host.prepare_runtime(self.base, name)
        host.baseline(self.base, name)
        self.runner = self.plugin/"bin/unittest_report.py"
        self.engine = self.plugin/"bin/deliver-engine"
        self.original = self.repo/c.product("14")
        if name.endswith("plain"):
            return
        (self.repo/".git/info/exclude").write_text(".agents/deliver\n.agents/worktrees\n")
        work = self.repo/".agents/worktrees/test"
        self.call("git", "worktree", "add", "-qb", "trial", work)
        self.work = work
        self.data = work/".agents/deliver"
        self.data.mkdir(parents=True)
        (self.data/"plan.md").write_text("Offline regression test")
        cfg = dict(product=[c.product("14")], tests=["tests/engine"], expected_failure=MARKER,
                   regression=dict(format="junit", path=PATH, id=TARGET, targeted=True),
                   test=[sys.executable, "-B", str(self.runner), "--phased"])
        (self.data/"config.json").write_text(json.dumps(cfg))
        self.view = json.loads(self.call(self.engine, "init", "--host", "codex", "--data-class", "eval",
                                         "--base", "main", "--config", ".agents/deliver/config.json",
                                         "--class", "patch", "--route", "light", "--order", "tests-first"))
        self.testfile = work/PATH
        self.testfile.write_text(SUITE)

    def call(self, *args, code=0):
        p = subprocess.run(args, cwd=self.work, env=self.env, text=True, capture_output=True, timeout=30)
        self.assertEqual(p.returncode, code, (args, p.stdout[-400:], p.stderr[-500:]))
        return p.stdout if not code else p.stderr

    def event(self, step, error=None):
        rev = str(self.view["revision"])
        output = self.call(self.engine, "event", step, "--flow", self.view["flow_id"], "--rev", rev,
                           "--id", step+rev, code=1 if error else 0)
        if error:
            self.assertIn(error, output)
            return
        self.view = json.loads(output)

    def fix(self):
        path = self.work/c.product("14")
        path.write_text(path.read_text().replace('interventions = sum(1 for event in state["journal"]',
                                                'interventions = sum(1 for event in events'))

    def test_repeated_invalidation_keeps_discovery(self):
        self.prepare()
        self.event("red")
        self.event("invalidate")
        self.testfile.write_text(SUITE + "\n    def test_added(self): self.fail('regression')\n")
        self.event("red")
        self.event("invalidate")
        self.testfile.write_text(SUITE)
        self.event("red", "expected_failure_missing")

    def test_real_red_green(self):
        self.prepare()
        self.event("red")
        red = self.data/"state.json"
        report = json.loads(red.read_text())["red_evidence"]["report"]
        self.assertEqual(len(ET.parse(self.work/report).findall("testcase")), 1)
        self.fix()
        self.event("implement")
        self.event("green")
        self.assertEqual(self.view["step"], "review")
        green = json.loads(red.read_text())["last_checks"]["test"]["report"]
        self.assertEqual(len(ET.parse(self.work/green).findall("testcase")), 13)

    def test_other_failure_blocks_green(self):
        self.prepare()
        self.testfile.write_text(SUITE.replace("self.value(), 1)", "self.value(), 99)"))
        self.event("red")
        self.fix()
        self.event("implement")
        self.event("green")
        self.assertNotEqual(self.view["step"], "review")

    def test_invalidation_rechecks_base_and_binds_new_suite(self):
        self.prepare()
        self.event("red")
        self.fix()
        self.event("implement")
        self.testfile.write_text(SUITE + "\n    def test_added(self):\n        self.assertEqual(self.value(), 1)\n")
        self.event("invalidate")
        self.event("green")
        s = json.loads((self.data/"state.json").read_text())
        self.assertEqual(s["step"], "review")
        red, green = s["red_evidence"], s["last_checks"]["test"]
        self.assertEqual(red["test_hash"], green["test_hash"])
        self.assertEqual(red["discovered"], green["discovered"])
        self.assertEqual(len(red["discovered"]), 14)
        self.assertIn("recheck", red["report"])
        self.assertIn("2 != 1", (self.work/red["log"]).read_text())
        self.assertEqual((red["phase"], green["phase"]), ("red", "green"))

    def test_drop_new_method_after_red(self):
        self.prepare()
        self.event("red")
        self.fix()
        self.event("implement")
        self.testfile.write_text(SUITE.partition("    def test_other")[0])
        self.event("invalidate")
        self.event("green", "expected_failure_missing")

    def test_invalid_targets(self):
        self.prepare()
        for edit in ("pass", 'self.skipTest("skip")', 'raise ValueError("regression 93")',
                     'self.fail("wrong marker")'):
            self.testfile.write_text(SUITE.replace('self.assertEqual(self.value(), 1, "regression 93")', edit))
            self.event("red", "expected_failure_missing")
        self.testfile.write_text(SUITE.replace("test_target", "test_missing"))
        self.event("red", "expected_failure_missing")

    def test_plain(self):
        self.prepare("14-plain")
        (self.work/PATH).write_text(SUITE)
        self.call(sys.executable, "-B", self.runner, "--plain-red", code=1)
        self.fix()
        self.call(sys.executable, "-B", self.runner, "--plain-green")
        c.verify_plain(self.work, self.plugin)
        (self.work/PATH).write_text(SUITE + "# changed\n")
        with self.assertRaises((ValueError, FileNotFoundError)):
            c.verify_plain(self.work, self.plugin)

    def test_plain_recheck(self):
        self.prepare("14-plain")
        (self.work/PATH).write_text(SUITE)
        self.call(sys.executable, "-B", self.runner, "--plain-red", code=1)
        self.fix()
        (self.work/PATH).write_text(SUITE + "# changed\n")
        self.call(sys.executable, "-B", self.runner, "--plain-green")
        c.verify_plain(self.work, self.plugin)
        self.assertIn("2 != 1", (self.work/".p93/recheck.log").read_text())
        (self.work/".p93/recheck.xml").unlink()
        with self.assertRaises(FileNotFoundError):
            c.verify_plain(self.work, self.plugin)

    def test_inventory_and_baseline_guards(self):
        self.prepare("14-plain")
        path = self.work/PATH
        path.write_text(SUITE)
        self.call(sys.executable, "-B", self.runner, "--plain-red", code=1)
        self.fix()
        self.call(sys.executable, "-B", self.runner, "--plain-green")
        report = self.work/".p93/green.xml"
        for change in ("duplicate", "omitted", "skip", "removed"):
            xml = ET.parse(report).getroot()
            manifest = xml.find("discovery")
            row = xml.find("testcase")
            if change == "duplicate":
                manifest.append(manifest[0])
            elif change == "skip":
                ET.SubElement(row, "skipped")
            else:
                xml.remove(row)
                if change == "removed":
                    identity = row.get("classname")+"."+row.get("name")
                    manifest.remove(next(x for x in manifest if x.get("id") == identity))
            ET.ElementTree(xml).write(report)
            with self.subTest(change=change), self.assertRaises(ValueError):
                c.verify_plain(self.work, self.plugin)
            self.call(sys.executable, "-B", self.runner, "--plain-green")

    def test_targeted_profile_requires_tests_first_junit(self):
        spec = dict(format="junit", targeted=True, path=PATH, id=TARGET)
        cfg = dict(tests=["tests/engine"], regression=spec)
        c.regression.validate(cfg, True)
        for required, fmt, flag in [(False, "junit", True), (True, "jest", True), (True, "junit", "true")]:
            spec.update(format=fmt, targeted=flag)
            with self.assertRaisesRegex(ValueError, "invalid_targeted_regression"):
                c.regression.validate(cfg, required)

    def test_plain_invalid_red_cannot_start_green(self):
        self.prepare("14-plain")
        (self.work/PATH).write_text(SUITE.replace(MARKER, "wrong marker"))
        self.call(sys.executable, "-B", self.runner, "--plain-red", code=2)
        self.fix()
        self.call(sys.executable, "-B", self.runner, "--plain-green", code=2)
        self.assertFalse((self.work/".p93/green.xml").exists())

    def test_import_error_outside_target_blocks_red(self):
        self.prepare()
        (self.work/"tests/engine/test_bad.py").write_text("raise ImportError('broken')")
        self.event("red", "expected_failure_missing")
