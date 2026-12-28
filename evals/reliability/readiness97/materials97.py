"""Private controller: assemble the first tests-first cycle of a single pilot attempt."""
import stat

import batch97
import brief97
import gate97
import prepare97
import suite97


def capture(work, pair, arm, role, flow, supplied):
    task, card = brief97.frozen_task(pair)
    if role in ("intake","spec"):
        if role == "spec" and (not flow or gate97.read(work)["flow_id"] != flow):
            raise ValueError("foreign specification flow")
        _, files, _ = brief97.capture(work,pair,arm,role)
        if supplied != files:
            raise ValueError("foreign initial materials")
        return files

    state = gate97.read(work)
    product, test = task["product"], task["tests"]
    branch = f"pilot97/{pair}-{arm}"
    base = brief97.BASE
    step = {"tests":"red", "implementation":"implement", "reviewer":"review"}[role]
    if (not flow or state["flow_id"] != flow or state["branch"] != branch
            or state["step"] != step or state["route"] != {"light":"light","full":"spec"}[arm]
            or state["diff_base"] != base or state["spec_order"] != "tests-first"
            or state["config"]["product"] != [product] or state["config"]["tests"] != [test]):
        raise ValueError("foreign session")
    snapshot = state["before"]["files"]
    if gate97.digest(snapshot) != state["snapshot"]:
        raise ValueError("invalid session snapshot")
    files = dict(batch97.snapshot(work,suite97.MODULES + ["checks.py",test]))
    for name, data in files.items():
        if name == test and role == "tests":
            if data is not None or name in snapshot:
                raise ValueError("premature test")
        elif (not data or snapshot.get(name) != "420:"+batch97.digest(data)
              or stat.S_IMODE((work/name).stat().st_mode) != 0o644):
            raise ValueError("changed session file")

    doc = "plan.md" if arm == "light" else "spec.md"
    path = ".agents/deliver/"+doc
    body = batch97.read(work,path)
    if not body:
        raise ValueError("missing brief")
    if arm == "full":
        mode = stat.S_IMODE((work/path).stat().st_mode)
        spec_hash = gate97.digest({path:f"{mode}:{batch97.digest(body)}"})
        approved = state["approvals"].get("gate_a") or {}
        if (state["config"]["specs"] != [path] or state["gates"]["gate_a"] != "approved"
                or state["spec_hash"] != spec_hash or approved.get("spec_hash") != spec_hash
                or approved.get("flow_id") != flow or approved.get("diff_base") != base):
            raise ValueError("unapproved specification")
    elif body != card:
        raise ValueError("foreign light plan")
    expected = {**files,doc:body} if role == "reviewer" else files
    if supplied != expected:
        raise ValueError("foreign role inputs")

    def git(*args):
        return prepare97.git(work,"--no-replace-objects",*args)

    if (git("rev-parse","HEAD").strip() != base.encode()
            or git("symbolic-ref","HEAD").strip() != ("refs/heads/"+branch).encode()):
        raise ValueError("wrong session checkout")
    for name in [*suite97.MODULES,"checks.py"]:
        original = git("cat-file","blob",base+":"+name)
        if name == product and role == "reviewer":
            files["base/"+product] = original
        elif files[name] != original:
            raise ValueError("unexpected base change")
    files["task.md"] = card
    if arm == "full":
        files[doc] = body
    return files
