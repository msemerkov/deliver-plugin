"""Private, ordered Gate B records for the two offline arms. No publication authority."""
import stat

import timing97

import batch97
import brief97
import gate97
import prepare97 as pilot


def checkout(book, pair, arm):
    if pair not in pilot.PAIRS or arm not in ("light","full"):
        raise ValueError("unknown pair or arm")
    return book.root.parent/f"{pair}-{arm}"/"work"


def capture(book, pair, arm, flow):
    work = checkout(book,pair,arm)
    task, card = brief97.frozen_task(pair)
    state = gate97.read(work)
    branch = f"pilot97/{pair}-{arm}"
    route = "light" if arm == "light" else "spec"
    files = gate97.approval(state,flow,state["revision"],branch,brief97.BASE,route=route)
    if set(files) != {*brief97.PATHS,task["tests"]}:
        raise ValueError("unexpected Gate B files")
    def git(*args):
        return pilot.git(work,"--no-replace-objects",*args)

    names = git("ls-files","--cached","--others","-z","--",":(exclude).agents/deliver/**")
    if (set(names.decode().split("\0")[:-1]) != set(files)
            or git("rev-parse","HEAD","refs/heads/main").splitlines()!=[brief97.BASE.encode()]*2
            or git("symbolic-ref","HEAD").strip()!=("refs/heads/"+branch).encode()
            or git("diff","--cached","--name-only",brief97.BASE)):
        raise ValueError("changed checkout")
    for path, fingerprint in files.items():
        data = batch97.read(work,path)
        if (not data or "420:"+batch97.digest(data) != fingerprint
                or stat.S_IMODE((work/path).stat().st_mode) != 0o644):
            raise ValueError("changed Gate B file")
    doc = ".agents/deliver/"+("plan.md" if arm=="light" else "spec.md")
    body = batch97.read(work,doc)
    if arm == "light":
        if body != card:
            raise ValueError("changed light plan")
    else:
        approval = state["approvals"]["gate_a"]
        mode = stat.S_IMODE((work/doc).stat().st_mode)
        if (not body or state["gates"]["gate_a"]!="approved" or approval["flow_id"]!=flow
                or approval["diff_base"]!=brief97.BASE or state["spec_hash"]!=approval["spec_hash"]
                or gate97.digest({doc:f"{mode}:{batch97.digest(body)}"})!=state["spec_hash"]):
            raise ValueError("changed Gate A specification")
    record = dict(arm=arm,flow=flow,revision=state["revision"],state=gate97.digest(state),
                snapshot=state["snapshot"],task=task["task_sha256"],brief=batch97.digest(body))
    key = f"{pair}-{arm}"
    if key in book.data.get("timing", {}):
        timer = book.data["timing"][key]
        timing97.completed(timer, key)
        record["timer"] = gate97.digest(timer)
    return record


def records(book, pair):
    book.check()
    if book.data["pending"]:
        raise ValueError("unresolved request")
    rows = book.data.get("pairs",{}).get(pair,[])
    order = pilot.PAIRS[pair][1]
    if ([row["arm"] for row in rows] != order[:len(rows)]
            or len({row["flow"] for row in rows}) != len(rows)):
        raise ValueError("wrong pair order or duplicate flow")
    return rows


def seal(book, pair, arm, flow):
    """Called after successful local acceptance, review and terminal Gate B."""
    with book.mutex:
        rows = records(book,pair)
        order = pilot.PAIRS[pair][1]
        if order[len(rows):len(rows)+1] != [arm] or any(row["flow"]==flow for row in rows):
            raise ValueError("unexpected arm or reused flow")
        row = capture(book,pair,arm,flow)
        book.data.setdefault("pairs",{})[pair] = rows+[row]
        book.save()


def verify(book, pair):
    with book.mutex:
        rows = records(book,pair)
        if len(rows) != 2:
            raise ValueError("both Gate B records required")
        for row in rows:
            if capture(book,pair,row["arm"],row["flow"]) != row:
                raise ValueError("pair record mismatch")
        return next(r.copy() for r in rows if r["arm"]=="light")
