"""gh fixture. The origin is a local bare Git repository."""
import json
from pathlib import Path
import subprocess
import sys

root = Path(__file__).parent
args = sys.argv[1:]
sha = subprocess.check_output(["/usr/bin/git", "rev-parse", "HEAD"], text=True).strip()
pr = root / "created"
done = (root / "passed").exists()
url = "https://github.com/fixture/local/actions/runs/19/job/20"
status = "SUCCESS" if done else "IN_PROGRESS"


def emit(value):
    print(json.dumps(value))
    sys.exit(0)


if args[:2] == ["pr", "create"]:
    with (root / "writes").open("a") as out:
        print("request", file=out)
    with pr.open("x") as f:
        f.write(args[args.index("--label") + 1])
    sys.exit(0)
if args[:2] == ["pr", "list"]:
    emit([dict(number=42, headRefOid=sha, isCrossRepository=False)] if pr.exists() else [])
if args[:3] == ["pr", "view", "42"]:
    if args[-1] == "headRefOid,labels":
        emit(dict(headRefOid=sha, labels=[dict(name=n) for n in pr.read_text().split(",")]))
    if args[-1] == "headRefOid":
        emit(dict(headRefOid=sha))
    check = dict(name="lint", workflowName="build", detailsUrl=url, status="IN_PROGRESS")
    if done:
        check.update(status="COMPLETED", conclusion="SUCCESS")
    emit(dict(headRefOid=sha, state="OPEN", statusCheckRollup=[check]))
if args[:2] == ["run", "list"] and args[args.index("--commit")+1] == sha:
    emit([dict(databaseId=19, workflowDatabaseId=1, number=1, attempt=1, headSha=sha,
               headBranch="feature/demo", event="pull_request",
               status="completed" if done else "in_progress", conclusion="success" if done else None,
               createdAt="2026-01-01T10:00:00Z", updatedAt="2026-01-01T10:02:00Z")])
if args[:3] == ["pr", "checks", "42"]:
    emit([dict(name="lint", workflow="build", link=url, state=status)])
if args[:2] == ["api", "graphql"]:
    rule = dict(headRefOid=sha, baseRefName="main", baseRef=dict(branchProtectionRule=None))
    emit(dict(data=dict(repository=dict(pullRequest=rule))))
if args == ["api", "repos/{owner}/{repo}/rules/branches/main?per_page=100"]:
    emit([])
sys.exit("unexpected local forge request: " + repr(args))
