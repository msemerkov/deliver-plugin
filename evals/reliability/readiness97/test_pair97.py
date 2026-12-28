"""Both offline Gate B decisions must survive a restart and remain current."""
import json
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest

import block97
import budget97
import gate97
import pair97
import prepare97
from test_prepare97 import solution


class BothDecisions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.book = budget97.Ledger.create(self.root/"book","subscription")
        self.addCleanup(lambda:self.book.close())

    def stage(self,arm,pair="01",flow=None):
        work = pair97.checkout(self.book,pair,arm)
        work.parent.mkdir()
        base = prepare97.install(work)
        branch = f"pilot97/{pair}-{arm}"
        prepare97.git(work,"switch","-qc",branch)
        product,text = solution(work,pair)
        product.write_text(text)
        files = {str(p.relative_to(work)):"420:"+pair97.batch97.digest(p.read_bytes())
                 for p in work.rglob("*") if p.is_file() and ".git" not in p.parts}
        data = work/".agents/deliver"
        data.mkdir(parents=True)
        flow = flow or pair+"-"+arm
        full = arm=="full"
        if full:
            (data/"spec.md").write_bytes(b"fixture")
            (data/"spec.md").chmod(0o600)
            spec = gate97.digest({".agents/deliver/spec.md":"384:"+pair97.batch97.digest(b"fixture")})
        else:
            (data/"plan.md").write_bytes(pair97.brief97.frozen_task(pair)[1])
            spec = gate97.digest({})
        evidence = dict(base=base,flow_id=flow,gate="gate_b",trusted=True,
                        snapshot=gate97.digest(files),spec_hash=spec,contract_hash=gate97.digest({}))
        decision = dict(type="approve",step="gate_b",next_step="publish",source="operator",
                        outcome="accepted",revision=1,evidence=evidence)
        state = dict(version=2,host="codex",mode="enforce",route="spec" if full else "light",
                     spec_order="tests-first",step="publish",flow_id=flow,revision=1,worktree=str(work),
                     gates=dict(gate_b="approved",gate_a="approved" if full else "skipped"),
                     approvals=dict(gate_a=dict(flow_id=flow,diff_base=base,spec_hash=spec)),
                     config=dict(terminal_only=True),diff_base=base,branch=branch,snapshot=evidence["snapshot"],
                     spec_hash=spec,contract_hash=evidence["contract_hash"],
                     before=dict(files=files,branch=branch,head=base),
                     journal=[dict(revision=0,next_step="gate_b"),decision])
        (data/"state.json").write_text(json.dumps(dict(state,checksum=gate97.digest(state))))
        pair97.seal(self.book,pair,arm,flow)
        return work

    def restart(self):
        self.book.close()
        self.book = budget97.Ledger(self.root/"book")

    def test_incomplete_pair_cannot_publish(self):
        light = self.stage("light")
        self.restart()
        trial = block97.Trial(light.parent,"01","light",self.book)
        with self.assertRaisesRegex(ValueError,"both Gate B"):
            block97.publish_local(trial)
        for name in ("private","journal","remote.git","calls"):
            self.assertFalse((light.parent/name).exists())

    def test_reopen_both_orders(self):
        for pair,(_,order) in prepare97.PAIRS.items():
            for arm in order:
                self.stage(arm,pair)
                self.restart()
            self.assertEqual(pair97.verify(self.book,pair)["flow"],pair+"-light")

    def test_wrong_order_and_duplicate(self):
        with self.assertRaisesRegex(ValueError,"unexpected arm"):
            pair97.seal(self.book,"01","full","wrong")
        self.stage("light")
        for arm in ("light","full"):
            with self.assertRaisesRegex(ValueError,"reused flow"):
                pair97.seal(self.book,"01",arm,"01-light")

    def test_changed_files_before_push(self):
        light = self.stage("light")
        full = self.stage("full")
        self.restart()
        forge = block97.PairForge(light.parent,self.book,"01")
        for path in (light/"test_01.py",full/"deliver_engine/token_audit.py",full/"checks.py",
                     light/".agents/deliver/plan.md",full/".agents/deliver/spec.md"):
            original = path.read_bytes()
            path.write_bytes(b"changed")
            with self.subTest(path=path),self.assertRaises(ValueError):
                forge.record("push")
            self.assertFalse((light.parent/"calls").exists())
            path.write_bytes(original)

    def test_drift_between_push_and_draft(self):
        light = self.stage("light")
        full = self.stage("full")
        forge = block97.PairForge(light.parent,self.book,"01")
        forge.record("push")
        (full/"extra.py").write_text("extra")
        with self.assertRaisesRegex(ValueError,"changed checkout"):
            forge.draft("branch","head","marker")
        self.assertEqual((light.parent/"calls").read_text(),"push\n")
        self.assertFalse((light.parent/"pr-42.json").exists())

    def test_changed_journal_with_recomputed_checksum(self):
        self.stage("light")
        full = self.stage("full")
        state = gate97.read(full)
        state["journal"][0]["note"] = "replacement"
        (full/".agents/deliver/state.json").write_text(json.dumps(dict(state,checksum=gate97.digest(state))))
        with self.assertRaisesRegex(ValueError,"record mismatch"):
            pair97.verify(self.book,"01")

    def test_controller_death_after_second_gate(self):
        self.stage("light")
        self.book.close()
        source = """
import os, signal, sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from test_pair97 import BothDecisions
import budget97
fixture = BothDecisions()
fixture.root = Path(sys.argv[2])
fixture.book = budget97.Ledger(fixture.root/"book")
fixture.stage("full")
os.kill(os.getpid(),signal.SIGKILL)
"""
        proc = subprocess.run([sys.executable,"-IB","-c",source,Path(__file__).resolve().parent,self.root],
                              timeout=20,capture_output=True)
        self.assertEqual(proc.returncode,-signal.SIGKILL,proc.stderr)
        self.restart()
        self.assertEqual(pair97.verify(self.book,"01")["flow"],"01-light")
        self.assertFalse((self.root/"01-light/calls").exists())

    def test_timing_sealed_across_restart(self):
        from types import SimpleNamespace
        import score97
        import timing97

        reviews = []
        now = 0
        for pair, arm in score97.ORDER:
            timer = timing97.Recorded(self.book, pair, arm, clock=lambda: now)
            waits = ["intake", "tests", "implementation", "gate_b"]
            if arm == "full":
                waits.append("gate_a")
            for reason in waits:
                with timer.operator(reason):
                    now += 1_000_000
            self.restart()
            now += 2_500_000
            resumed = timing97.Recorded(self.book, pair, arm, clock=lambda: now, resume=True)
            resumed.finish()
            self.stage(arm, pair)
            reviews.append(SimpleNamespace(key=(pair, arm), flow=pair+"-"+arm))
        self.restart()
        times = score97.read_times(self.book, reviews)
        self.assertEqual(list(times.values()), [(2, 4), (2, 5), (2, 5), (2, 4)])
        rows = score97.with_times(score97.control_rows(), times)
        report = score97.summarize(rows, {})
        self.assertEqual(report["arms"]["full"]["operator_ms"]["total"], 10)
        self.assertEqual(report["arms"]["light"]["active_ms"]["total"], 4)
        self.assertNotIn("01-light", json.dumps(report))
        self.assertNotIn("boot", json.dumps(report))
        for bad in (reviews[:-1], reviews[::-1], reviews[:3] + reviews[:1]):
            with self.assertRaises(ValueError):
                score97.read_times(self.book, bad)
        reviews[0].flow = "other"
        with self.assertRaises(ValueError):
            score97.read_times(self.book, reviews)
        reviews[0].flow = "01-light"
        self.book.data["timing"]["01-light"]["last"] -= 1
        self.book.save()
        self.restart()
        with self.assertRaises(ValueError):
            score97.read_times(self.book, reviews)
        with self.assertRaisesRegex(ValueError, "record mismatch"):
            pair97.verify(self.book, "01")
