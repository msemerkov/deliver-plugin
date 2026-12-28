"""Only synthetic Actions responses, private disposable Git and temporary budgets."""
import copy
import os
import signal
import subprocess
import sys
import unittest
from pathlib import Path

import actions97
from budget97 import Ledger, Stop
import repository97
import staging97
from test_delivery97 import Published, Forge, replay


class Answers:
    def __init__(self, branch, head, number=42, run_id=19, job_id=20):
        self.number = number
        repo = dict(id=1513698455, full_name=repository97.REPO)
        pr = dict(number=number, head=dict(ref=branch,sha=head,repo=dict(id=repo["id"])),
                  base=dict(ref="main",sha=repository97.BASE,repo=dict(id=repo["id"])))
        self.run = dict(id=run_id, workflow_id=7, name="Pilot 97",path=".github/workflows/pilot97.yml",
                        event="pull_request", run_attempt=1, head_branch=branch, head_sha=head,
                        status="completed", conclusion="success", pull_requests=[pr],
                        repository=repo,head_repository=repo)
        self.job = dict(id=job_id,run_id=run_id,run_attempt=1,head_sha=head,name="pilot97-check",
                        status="completed",conclusion="success",started_at="2026-12-27T14:00:00Z",
                        completed_at="2026-12-27T14:01:01Z")
        self.before_jobs = lambda: None

    def runs(self, branch, head):
        return dict(total_count=1,workflow_runs=[copy.deepcopy(self.run)])

    def jobs(self, run_id, attempt):
        self.before_jobs()
        return dict(total_count=1,jobs=[copy.deepcopy(self.job)])


class Responses(unittest.TestCase):
    def setUp(self):
        self.ref = dict(branch="pilot97/01-light",head="b"*40,number=42,base=repository97.BASE)
        fixture = Answers(self.ref["branch"],self.ref["head"])
        self.run_row, self.job = fixture.run, fixture.job

    def test_bad_run(self):
        for changes in (dict(id=True),dict(run_attempt=2),dict(run_attempt=True),dict(event="push"),
                        dict(path="other"),dict(head_sha="other"),dict(head_branch="x"),
                        dict(pull_requests=[]),dict(repository=dict(id=4)),dict(head_repository=None)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                actions97.run_key(dict(self.run_row,**changes),self.ref)
        for key,value in (("number",43),("head",dict(ref="fork")),("base",dict(ref="x"))):
            run = copy.deepcopy(self.run_row)
            run["pull_requests"][0][key] = value
            with self.assertRaises(ValueError):
                actions97.run_key(run,self.ref)

    def test_bad_job(self):
        for changes in (dict(run_id=22),dict(id=0),dict(name="lint"),dict(head_sha="x"),
                        dict(run_attempt=2),dict(run_attempt=True)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                actions97.job_key(dict(self.job,**changes),self.run_row)

    def test_duration(self):
        for bad in (None,"bad","2026-12-27T14:01:01","2026-12-27T13:59:59Z","2026-12-27T14:00:00Z"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                actions97.duration(dict(self.job,completed_at=bad))
        self.assertEqual(actions97.duration(dict(self.job,completed_at="2026-12-27T14:01:00.001Z")),61)

    def test_ambiguous_pages(self):
        for data in (dict(total_count=2,jobs=[self.job]),dict(total_count=1,jobs=[]),
                     dict(total_count=True,jobs=[self.job]),dict(total_count=2,jobs=[self.job]*2)):
            with self.assertRaises(ValueError):
                actions97.one(data,"jobs")


def poll(root,pair,checkpoint=lambda point:None):
    with staging97.resume(root/"base",root/"private",root/"journal",pair,"flow",1) as candidate, \
            Ledger(root/"book") as book:
        fixture = Answers("pilot97/"+pair+"-light",candidate.pin.head)
        return actions97.observe(candidate,Forge(root),fixture,book,checkpoint)


class Actions(Published,unittest.TestCase):
    def prepare(self,pair="01"):
        self.setup_pair(pair)
        replay(self.tmp,pair)
        self.answers = Answers(f"pilot97/{pair}-light",self.pin.head)
        self.book = Ledger.create(self.tmp/"book","subscription")
        self.addCleanup(self.book.close)
        self.candidate = self.enterContext(staging97.resume(self.root,self.tmp/"private",self.journal,
                                                          pair,"flow",1))

    def observe(self):
        return actions97.observe(self.candidate,self.forge,self.answers,self.book)

    def test_recover(self):
        self.prepare("02")
        self.answers.run.update(status="in_progress",conclusion=None)
        self.answers.job.update(status="in_progress",conclusion=None,completed_at=None)
        self.assertEqual(self.observe()["status"],"waiting")
        self.assertEqual(self.book.report()["ci_minutes"],0)
        self.book.close()
        code = """
from test_actions97 import *
def crash(point):
    if point == sys.argv[2]:
        os.kill(os.getpid(),signal.SIGKILL)
poll(Path(sys.argv[1]),"02",crash)
"""
        for point in ("observed","charged"):
            proc = subprocess.run([sys.executable,"-B","-c",code,self.tmp,point],
                                  cwd=staging97.HERE,capture_output=True,timeout=60)
            self.assertEqual(proc.returncode,-signal.SIGKILL,proc.stderr[-500:])
        first = poll(self.tmp,"02")
        self.assertEqual(first["status"],"success")
        self.assertEqual(first,poll(self.tmp,"02"))
        with Ledger(self.tmp/"book") as book:
            self.assertEqual(book.report()["ci_minutes"],2)
            self.assertEqual(book.data["ci"]["2"]["seconds"],61)
        self.assertEqual(self.calls(),["push","draft"])

    def test_replaced_run(self):
        self.prepare()
        self.answers.run.update(status="queued",conclusion=None)
        self.answers.jobs = lambda *_: dict(total_count=0,jobs=[])
        self.assertEqual(self.observe()["status"],"waiting")
        self.answers = Answers("pilot97/01-light",self.pin.head,run_id=21)
        with self.assertRaises(Stop):
            self.observe()
        self.assertTrue(self.book.report()["stop"])

    def test_charge_failed_job(self):
        self.prepare()
        self.answers.run["conclusion"] = self.answers.job["conclusion"] = "failure"
        self.assertEqual(self.observe()["status"],"failed")
        self.assertEqual(self.book.report()["ci_minutes"],2)
        self.answers.run["conclusion"] = self.answers.job["conclusion"] = "success"
        with self.assertRaises(Stop):
            self.observe()

    def test_head_changed_during_jobs(self):
        self.prepare()
        from prepare97 import git
        self.answers.before_jobs = lambda:git(self.forge.repo,"update-ref","refs/heads/pilot97/01-light","main")
        with self.assertRaises(Stop):
            self.observe()
        self.assertTrue(self.book.report()["stop"])
        self.assertEqual(self.calls(),["push","draft"])

    def test_bill_before_workflow_finishes(self):
        self.prepare()
        self.answers.run.update(status="in_progress",conclusion=None)
        self.assertEqual(self.observe()["status"],"waiting")
        self.assertEqual(self.book.report()["ci_minutes"],2)
        self.answers.run.update(status="completed",conclusion="success")
        self.assertEqual(self.observe()["status"],"success")
        self.assertEqual(self.book.report()["ci_minutes"],2)
        (self.journal/"01-fixture-job").unlink()
        with self.assertRaises(Stop):
            self.observe()

    def test_rerun_race(self):
        self.prepare()
        self.answers.before_jobs = lambda:self.answers.run.update(run_attempt=2)
        with self.assertRaises(Stop):
            self.observe()
        self.assertEqual(self.book.report()["ci_minutes"],2)
        self.assertFalse((self.journal/"01-fixture-ci-result").exists())

    def test_timeout_keeps_overrun(self):
        self.prepare()
        self.answers.job["completed_at"] = "2026-12-27T14:15:01Z"
        with self.assertRaises(Stop):
            self.observe()
        self.assertEqual(self.book.report()["ci_minutes"],16)
        self.assertFalse((self.journal/"01-fixture-ci-result").exists())

    def test_no_runs_yet(self):
        self.prepare()
        self.answers.runs = lambda *_: dict(total_count=0,workflow_runs=[])
        self.assertEqual(self.observe()["status"],"waiting")
        self.assertEqual(self.book.report()["ci_minutes"],0)
        self.assertFalse((self.journal/"01-fixture-ci-result").exists())

    def test_adapter_resume(self):
        import github97
        from test_github97 import Responses
        self.prepare()
        data = Responses("pilot97/01-light", self.pin.head)
        self.answers = github97.Actions(42,data.get,data.pages)
        result = self.observe()
        self.assertEqual(result["status"],"success")
        self.assertEqual(self.observe(),result)
        self.assertEqual(self.book.report()["ci_minutes"],2)
        self.assertEqual(self.calls(),["push","draft"])
        data.runs[0]["workflow_runs"][0]["pull_requests"] = []
        with self.assertRaises(Stop):
            self.observe()
        self.assertTrue(self.book.report()["stop"])

    def test_adapter_wrong_pr_before_reads(self):
        import github97
        from test_github97 import Responses
        self.prepare()
        data = Responses("pilot97/01-light", self.pin.head)
        self.answers = github97.Actions(43,data.get,data.pages)
        with self.assertRaises(Stop):
            self.observe()
        self.assertEqual(data.calls,[])
        self.assertEqual(self.book.report()["ci_minutes"],0)
