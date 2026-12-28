"""GitHub read adapter tests with no network or access to account credentials."""
import copy
import subprocess
import unittest
from unittest.mock import patch

import actions97
import github97
import repository97
import test_actions97 as local


class Responses:
    def __init__(self, branch="pilot97/01-light", head="b"*40, run_id=19, job_id=20):
        fixture = local.Answers(branch,head,run_id=run_id,job_id=job_id)
        self.run_id = run_id
        self.repo = dict(id=repository97.REPOSITORY_ID,full_name=repository97.REPO,private=True)
        self.pr = copy.deepcopy(fixture.run["pull_requests"][0])
        self.pr.update(state="open",draft=True)
        for side in ("base","head"):
            self.pr[side]["repo"] = self.repo
        self.workflow = dict(id=7,name="Pilot 97",path=actions97.WORKFLOW,state="active")
        self.runs = [fixture.runs(branch,head)]
        self.jobs = [fixture.jobs(run_id,1)]
        self.calls = []
        self.after_jobs = lambda: None

    def get(self,path):
        self.calls.append(path)
        if path == "":
            return self.repo
        if path == "/pulls/42":
            return self.pr
        if path == "/actions/workflows/pilot97.yml":
            return self.workflow
        raise AssertionError(path)

    def pages(self,path):
        self.calls.append(path)
        if path.startswith("/actions/workflows/") and "/runs?" in path:
            return copy.deepcopy(self.runs)
        if path == f"/actions/runs/{self.run_id}/attempts/1/jobs?per_page=100":
            self.after_jobs()
            return copy.deepcopy(self.jobs)
        raise AssertionError(path)


class ReadAdapter(unittest.TestCase):
    def setUp(self):
        self.data = Responses()
        self.api = github97.Actions(42,self.data.get,self.data.pages)
        self.args = ("pilot97/01-light","b"*40)

    def test_scoped_queries(self):
        self.assertEqual(self.api.runs(*self.args),self.data.runs[0])
        self.assertEqual(self.api.jobs(19,1),self.data.jobs[0])
        query, = [x for x in self.data.calls if "/runs?" in x]
        self.assertIn("head_sha="+"b"*40,query)
        self.assertIn("event=pull_request",query)
        self.assertIn("branch=pilot97%2F01-light",query)
        self.assertGreaterEqual(self.data.calls.count("/pulls/42"),2)

    def test_missing_or_unrelated_pr(self):
        run = self.data.runs[0]["workflow_runs"][0]
        link = run["pull_requests"][0]
        for refs in (None,[],[dict(link,number=43)],[link,link]):
            run["pull_requests"] = refs
            with self.assertRaises(ValueError):
                self.api.runs(*self.args)

    def test_truncated_or_ambiguous_pages(self):
        first = self.data.runs[0]
        for pages in ([],[first,first],[dict(first,total_count=2)],
                      [dict(first,total_count=0)], [None]):
            self.data.runs = pages
            with self.assertRaises(ValueError):
                self.api.runs(*self.args)

    def test_hidden_second_job(self):
        self.api.runs(*self.args)
        self.data.jobs *= 2
        with self.assertRaises(ValueError):
            self.api.jobs(19,1)

    def test_workflow_drift(self):
        saved = self.data.workflow.copy()
        for change in (dict(id=8),dict(name="other"),dict(path="elsewhere"),dict(state="disabled_manually")):
            self.data.workflow = dict(saved,**change)
            with self.assertRaises(ValueError):
                self.api.runs(*self.args)

    def test_reject_foreign_destination(self):
        for args in (("pilot97/01-full",self.args[1]),("pilot97/01-light","main")):
            with self.assertRaises(ValueError):
                self.api.runs(*args)
        self.assertFalse(self.data.calls)
        self.data.repo["private"] = False
        with self.assertRaises(ValueError):
            self.api.runs(*self.args)

    def test_reject_stale_job_lookup(self):
        with self.assertRaises(ValueError):
            self.api.jobs(19,1)
        self.api.runs(*self.args)
        with self.assertRaises(ValueError):
            self.api.jobs(20,1)
        with self.assertRaises(ValueError):
            self.api.jobs(19,2)
        self.data.runs = [dict(total_count=0,workflow_runs=[])]
        self.api.runs(*self.args)
        with self.assertRaises(ValueError):
            self.api.jobs(19,1)

    def test_changed_draft(self):
        self.api.runs(*self.args)
        self.data.after_jobs = lambda:self.data.pr.update(draft=False)
        with self.assertRaises(ValueError):
            self.api.jobs(19,1)

    def test_read_only_transport(self):
        with patch.object(subprocess,"check_output",return_value=b'[{"total_count":0}]') as cmd:
            self.assertEqual(github97.pages("/actions/workflows/7/runs?per_page=100"),[dict(total_count=0)])
            args = cmd.call_args.args[0]
            self.assertEqual(args[args.index("--method")+1],"GET")
            self.assertIn("--paginate",args)
            self.assertIn("--slurp",args)
            self.assertEqual(args[-1],"repos/"+repository97.REPO+"/actions/workflows/7/runs?per_page=100")

    def test_transport_failure(self):
        with patch.object(subprocess,"check_output",side_effect=subprocess.CalledProcessError(1,["gh"])):
            with self.assertRaises(ValueError):
                github97.Actions(42).runs(*self.args)

    def test_workflow_replaced_while_waiting(self):
        self.data.runs = [dict(total_count=0,workflow_runs=[])]
        self.api.runs(*self.args)
        self.data.workflow["id"] = 8
        with self.assertRaises(ValueError):
            self.api.runs(*self.args)

    def test_merge_sha_is_not_head(self):
        self.data.runs[0]["workflow_runs"][0]["head_sha"] = "a"*40
        with self.assertRaises(ValueError):
            self.api.runs(*self.args)

    def test_fork_with_same_branch(self):
        self.data.pr["head"]["repo"] = dict(self.data.repo,id=3)
        with self.assertRaises(ValueError):
            self.api.runs(*self.args)

    def test_head_drift_after_list(self):
        self.api.runs(*self.args)
        self.data.after_jobs = lambda:self.data.pr["head"].update(sha="a"*40)
        with self.assertRaises(ValueError):
            self.api.jobs(19,1)

    def test_never_retry_as_write(self):
        with patch.object(subprocess,"check_output",side_effect=subprocess.TimeoutExpired("gh",30)) as cmd:
            with self.assertRaises(ValueError):
                github97.Actions(42).runs(*self.args)
            cmd.assert_called_once()
