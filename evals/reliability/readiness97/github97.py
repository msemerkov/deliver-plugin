"""GET-only GitHub Actions adapter for the two private pilot branches."""
import json
import re
import subprocess
from urllib.parse import urlencode

from actions97 import WORKFLOW, job_key, one, positive, run_key
from delivery97 import require
import repository97 as repo


def pages(path):
    raw = subprocess.check_output(
        ["gh", "api", "--hostname", "github.com", "--method", "GET",
         "--paginate", "--slurp", "repos/" + repo.REPO + path],
        stderr=subprocess.DEVNULL, timeout=30)
    return json.loads(raw)


def fetch(reader, path):
    try:
        return reader(path)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise ValueError("GitHub read failed") from exc


def repository(data):
    require(isinstance(data,dict) and data.get("id") == repo.REPOSITORY_ID
            and data.get("full_name") == repo.REPO and data.get("private") is True,
            "wrong or non-private repository")


class Actions:
    """The expected PR number comes from the controller, never from a run."""
    def __init__(self, number, get=repo.get, lists=pages):
        require(positive(number),"invalid PR number")
        self.number = number
        self.get = get
        self.lists = lists
        self.selected = None
        self.workflow_id = None

    def current(self, ref):
        repository(fetch(self.get,""))
        workflow = fetch(self.get,"/actions/workflows/pilot97.yml")
        require(isinstance(workflow,dict) and positive(workflow.get("id"))
                and workflow.get("name") == "Pilot 97" and workflow.get("path") == WORKFLOW
                and workflow.get("state") == "active","wrong workflow")
        pr = fetch(self.get,f"/pulls/{self.number}")
        require(isinstance(pr,dict) and positive(pr.get("number")) and pr["number"] == self.number
                and pr.get("state") == "open" and pr.get("draft") is True, "wrong draft")
        for field, branch, sha in (("base","main",repo.BASE),("head",ref["branch"],ref["head"])):
            side = pr.get(field)
            require(isinstance(side,dict) and side.get("ref")==branch and side.get("sha")==sha,
                    "PR revision changed")
            repository(side.get("repo"))
        require(self.workflow_id in (None,workflow["id"]), "workflow replaced")
        self.workflow_id = workflow["id"]
        return self.workflow_id

    def page(self, path, key):
        data = fetch(self.lists,path)
        # With one allowed result and per_page=100 any further page is a conflict.
        require(isinstance(data,list) and len(data)==1 and isinstance(data[0],dict),
                "missing or extra response page")
        return data[0],one(data[0],key)

    def runs(self, branch, head):
        self.selected = None
        require(branch in ("pilot97/01-light","pilot97/02-light") and isinstance(head,str)
                and re.fullmatch("[0-9a-f]{40}",head), "invalid pilot branch or SHA")
        ref = dict(number=self.number,branch=branch,head=head,base=repo.BASE)
        workflow = self.current(ref)
        query = urlencode(dict(branch=branch,head_sha=head,event="pull_request",per_page=100))
        page, run = self.page(f"/actions/workflows/{workflow}/runs?{query}","workflow_runs")
        if run is None:
            require(self.current(ref)==workflow,"workflow changed")
        else:
            require(run_key(run,ref)["workflow"]==workflow,"workflow ID changed")
            self.selected = ref,run
        return page

    def jobs(self, run_id, attempt):
        selected, self.selected = self.selected,None
        require(selected and positive(run_id) and run_id==selected[1]["id"]
                and positive(attempt) and attempt==1,"unexpected job request")
        ref, run = selected
        page, job = self.page(f"/actions/runs/{run_id}/attempts/1/jobs?per_page=100","jobs")
        if job is not None:
            job_key(job,run)
        require(self.current(ref)==run["workflow_id"],"workflow changed during observation")
        return page
