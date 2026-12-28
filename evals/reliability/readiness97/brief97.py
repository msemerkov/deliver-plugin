"""Bound intake and spec replies for the offline, single-writer pilot controller."""
import json
import os
import secrets
import stat

import batch97
import gate97
import prepare97 as pilot
import repository97
import roles97
import suite97


MANIFEST = "2b197b075d180e2135b465d7400a124f5495265520808d2848775974dbd71cea"
BASE = repository97.BASE
PATHS = (*suite97.MODULES, "checks.py", ".github/workflows/pilot97.yml")


def frozen_task(pair):
    raw = batch97.read(pilot.SOURCE, "manifest.json")
    if not raw or batch97.digest(raw) != MANIFEST:
        raise ValueError("manifest changed")
    manifest = json.loads(raw)
    task, = [row for row in manifest["pairs"] if row["id"] == pair]
    card = batch97.read(pilot.SOURCE, pair+".md")
    if not card or batch97.digest(card) != task["task_sha256"] or manifest["base"] != BASE:
        raise ValueError("changed task")
    return task, card


def capture(work, pair, arm, role):
    if (pair not in pilot.PAIRS or arm not in ("light", "full")
            or role not in ("intake", "spec") or role == "spec" and arm != "full"):
        raise ValueError("unexpected brief assignment")
    task, card = frozen_task(pair)
    branch = f"pilot97/{pair}-{arm}"

    def git(*args):
        return pilot.git(work, "--no-replace-objects", *args)

    if (git("rev-parse","HEAD","refs/heads/main").splitlines() != [BASE.encode()]*2
            or git("symbolic-ref","HEAD").strip() != ("refs/heads/"+branch).encode()
            or git("diff","--cached","--name-only",BASE)
            or git("ls-files","--others","--",":(exclude).agents/**")):
        raise ValueError("unexpected starting tree")
    files = {}
    for name in PATHS:
        data = batch97.read(work,name)
        if (data != git("cat-file","blob",BASE+":"+name)
                or stat.S_IMODE((work/name).stat().st_mode) != 0o644):
            raise ValueError("modified base input")
        files[name] = data
    files["task.md"] = card
    data = work/".agents/deliver"
    if work.resolve(strict=True) != work or data.resolve(strict=True) != data:
        raise ValueError("redirected controller")
    state = None
    if role == "spec":
        state = gate97.read(work)
        if (state["step"] != "spec" or state["route"] != "spec"
                or state["branch"] != branch or state["diff_base"] != BASE
                or state["config"]["product"] != [task["product"]]
                or state["config"]["tests"] != [task["tests"]]
                or state["config"]["specs"] != [".agents/deliver/spec.md"]):
            raise ValueError("wrong spec phase")
    elif os.path.lexists(data/"state.json"):
        raise ValueError("already initialized")
    if any(os.path.lexists(data/name) for name in ("plan.md","spec.md")):
        raise ValueError("brief already exists")
    request = dict(role=role, pair=pair, arm=arm, base=BASE, branch=branch, order="tests-first",
                   product=task["product"], tests=task["tests"], target=suite97.target(pair))
    return request, files, gate97.digest([request, task["task_sha256"], state])


def collect(work, pair, arm, role, respond):
    request, files, binding = capture(work,pair,arm,role)
    card = files["task.md"]
    request["binding"] = gate97.digest([binding,secrets.token_hex(16)])
    content = roles97.decode(respond(request.copy(),files),request)
    if role == "intake" and content != card:
        raise ValueError("intake must preserve the frozen task")
    if capture(work,pair,arm,role)[2] != binding:
        raise ValueError("stale brief")
    if role == "spec" or arm == "light":
        root = work/".agents/deliver"
        dest = root/("spec.md" if role == "spec" else "plan.md")
        with os.fdopen(os.open(dest,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        batch97.sync_dir(root)
