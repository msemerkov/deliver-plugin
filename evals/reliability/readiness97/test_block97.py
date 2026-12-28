"""Portable evidence checks, plus sandboxed oracle tests on the rehearsal host."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

import block97 as block
import suite97
import prepare97 as pilot
from test_prepare97 import solution


def reference(root,pair):
    pilot.install(root)
    path, fixed = solution(root,pair)
    path.write_text(fixed)
    files = {str(p.relative_to(root)):block.batch97.digest(p.read_bytes())
             for p in (path,root/f"test_{pair}.py")}
    pilot.git(root,"add","--",*files)
    pilot.git(root,"commit","-qm",f"Pilot 97 pair {pair} light")
    return files,pilot.git(root,"rev-parse","HEAD").decode().strip()


class Rehearsal(unittest.TestCase):
    def test_receipts(self):
        rows = list(map(json.loads,(pilot.SOURCE/"rehearsal.jsonl").read_text().splitlines()))
        self.assertEqual([(r["pair"],r["arm"]) for r in rows],
                         [("01","light"),("01","full"),("02","full"),("02","light")])
        calls = minutes = 0
        with tempfile.TemporaryDirectory() as tmp:
            expected = {p:reference(Path(tmp)/p,p) for p in pilot.PAIRS}
        for row in rows:
            full = row["arm"]=="full"
            pair = row["pair"]
            files,head = expected[pair]
            roles = ["intake"]+(["spec"] if full else [])+["tests","implementation","reviewer"]
            events = (["spec","spec_review","gate_a"] if full else [])+[
                "red","implement","green","review","gate_b"]
            calls += len(roles)
            self.assertTrue(row["fixture"] and row["acceptance"])
            self.assertEqual(row["engine"],json.loads(block.FROZEN.read_bytes())["engine_sha256"])
            self.assertEqual(row["base"],block.repository97.BASE)
            self.assertEqual(row["files"],files)
            self.assertEqual(row["events"],events)
            self.assertEqual(row["roles"],roles)
            self.assertEqual(row["quota_checks"],calls)
            order = pilot.PAIRS[pair][1]
            if row["arm"] == order[-1]:
                minutes += 2
            if full:
                self.assertIsNone(row["ci"])
            else:
                self.assertEqual(row["ci"],dict(after_gate_b=order,head=head,number=42,calls=["push","draft"],
                    run=10+int(pair),attempt=1,check="pilot97-check",
                    charge=dict(job=str(20+int(pair)),seconds=61,minutes=2),
                    states=["waiting","success","success"]))
            self.assertEqual(row["budget"],dict(tokens=90*calls,microcredits=22200*calls,
                ci_minutes=minutes,usd_micros_reserved_ci_included=180000,pending=None,stop=None))

    def test_reject_full_publication_before_staging(self):
        with self.assertRaisesRegex(ValueError,"full cannot publish"):
            block.publish_local(block.Trial(Path("/unused"),"02","full",None))

    def test_targeted_and_full_suite(self):
        for phase in ("red","green"):
            with tempfile.TemporaryDirectory() as tmp:
                report = Path(tmp)/"report.xml"
                env = dict(DELIVER_TEST_PHASE=phase,DELIVER_TEST_ID=suite97.target("01"),
                           DELIVER_TEST_PATH="test_01.py",DELIVER_TEST_REPORT=str(report))
                with patch.dict(os.environ,env), patch.object(suite97.batch97,"snapshot",return_value=()), \
                        patch.object(suite97.runner97,"run",side_effect=[42] if phase=="red" else [0]*3) as run:
                    self.assertEqual(suite97.run("01"),int(phase=="red"))
                cases = ET.parse(report).findall("testcase")
                self.assertEqual([x.args[1] for x in run.call_args_list],
                                 ["target.py"]+([] if phase=="red" else ["checks.py","test_01.py"]))
                self.assertEqual(len(cases),1 if phase=="red" else 3)
                self.assertEqual(cases[0].find("failure") is not None,phase=="red")

    def test_wrong_target_rejected(self):
        with patch.dict(os.environ,dict(DELIVER_TEST_PHASE="red",DELIVER_TEST_ID=suite97.target("02"),
                                       DELIVER_TEST_PATH="test_01.py")), self.assertRaises(ValueError):
            suite97.run("01")

    def test_green_cannot_skip_failed_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp)/"report.xml"
            env = dict(DELIVER_TEST_PHASE="green",DELIVER_TEST_ID=suite97.target("02"),
                       DELIVER_TEST_PATH="test_02.py",DELIVER_TEST_REPORT=str(report))
            with patch.dict(os.environ,env), patch.object(suite97.batch97,"snapshot",return_value=()), \
                    patch.object(suite97.runner97,"run",side_effect=[0,42]), self.assertRaises(ValueError):
                suite97.run("02")
            self.assertFalse(report.exists())

    @unittest.skipUnless(sys.platform=="darwin","requires macOS test isolation")
    def test_oracle_ignores_participant_test_and_other_modules(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            main, work = root/"main",root/"work"
            pilot.install(main)
            pilot.git(main,"worktree","add","-q","-b","local",work,"main")
            path, fixed = solution(work,"01")
            product = str(path.relative_to(work))
            (work/"test_01.py").write_text("raise SystemExit(0)")
            (work/"deliver_engine/metrics.py").write_text("raise SystemExit(0)")
            with self.assertRaises(RuntimeError):
                block.acceptance(root,"01",product)
            path.write_text(fixed)
            block.acceptance(root,"01",product)
