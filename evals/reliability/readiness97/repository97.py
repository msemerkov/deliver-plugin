"""Read-only preflight for the private pilot, run again before each push and PR."""
import json
import subprocess

REPO = "msemerkov/deliver-pilot97"
REPOSITORY_ID = 1513698455
BASE = "2b1962114c9add441840e459d18482bcc0d3ed68"
CHECKOUT = "actions/checkout@d23441a48e516b6c34aea4fa41551a30e30af803"


def get(path):
    return json.loads(subprocess.check_output(
        ["gh", "api", "--hostname", "github.com", "repos/" + REPO + path], timeout=30))


def check(fetch=get):
    def require(ok, label):
        if not ok:
            raise ValueError("CI blocked: " + label)

    def verify_main():
        repo = fetch("")
        require(repo["id"] == REPOSITORY_ID and repo["full_name"] == REPO
                and repo["private"] is True and repo["visibility"] == "private"
                and repo["default_branch"] == "main" and repo["archived"] is False
                and repo["disabled"] is False, "repository")
        branch = fetch("/branches/main")
        require(branch["name"] == "main" and branch["commit"]["sha"] == BASE, "main")
        return branch["protected"]

    verify_main()
    require([u["login"] for u in fetch("/collaborators")] == ["msemerkov"], "access")
    for path in ("/actions/secrets", "/actions/variables", "/environments"):
        require(fetch(path)["total_count"] == 0, path)
    for path in ("/deployments", "/hooks"):
        require(fetch(path) == [], path)
    actions = fetch("/actions/permissions")
    require(actions["enabled"] is True and actions["allowed_actions"] == "selected", "actions")
    selected = fetch("/actions/permissions/selected-actions")
    require(selected["patterns_allowed"] == [CHECKOUT] and selected["verified_allowed"] is False
            and selected["github_owned_allowed"] is False, "allowlist")
    workflow = fetch("/actions/permissions/workflow")
    require(workflow["default_workflow_permissions"] == "read"
            and workflow["can_approve_pull_request_reviews"] is False, "workflow token")
    forks = fetch("/actions/permissions/fork-pr-workflows-private-repos")
    require(forks["run_workflows_from_fork_pull_requests"] is False, "fork triggers")
    workflows = fetch("/actions/workflows")
    require(workflows["total_count"] == 1 and
            [(w["path"], w["state"]) for w in workflows["workflows"]] ==
            [(".github/workflows/pilot97.yml", "active")], "workflow")
    return dict(repository=REPO, base=BASE, protected=verify_main(), automatic_merge=False)


if __name__ == "__main__":
    print(json.dumps(check()))
