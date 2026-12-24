"""Read-only pilot audit. Hide session, role and issue IDs until adjudication."""
import argparse
import json
from pathlib import Path
import tempfile

import pilot as p


def read(path):
    return json.loads(path.read_text())


def issue_view(issue):
    return {k: issue[k] for k in ("location", "summary", "fix")}


def audit(base):
    state = read(base/"state.json")
    block = state.get("block", 1)
    jobs = p.plan(block)
    stop, limit = p.policy(block)
    p.require((state["stop"], state["limit"]) == (stop, limit), "wrong budget")
    p.require(state["status"] == "review_required" and len(state["results"]) == len(jobs)
              and not state["active"] and not state["pending"], "incomplete pilot")
    seen, threads, rows = {}, set(), []
    for index, (r, (key, role, cap)) in enumerate(zip(state["results"], jobs), 1):
        p.require((index,key,role,cap) == (r["index"],r["key"],r["role"],r["cap"]), "plan mismatch")
        folder = base/f"{index:02}"
        monitor = p.host.Monitor(folder,state["model"])
        monitor.scan(final=True)
        thread = p.c.key(monitor.root)
        p.require(thread not in threads
                  and len(monitor.meta) == 1 and not monitor.expected, "session mismatch")
        threads.add(thread)
        usage = p.c.totals(monitor.ledger)
        p.require(not seen.keys() & monitor.ledger.keys() and r["usage"] == usage
                  and 0 < usage["total"] < cap, "usage mismatch")
        seen.update(monitor.ledger)
        work = folder/"work"
        p.require(p.c.digest(work) == r["snapshot"], "changed snapshot")
        files = {f.name:f.read_text() for f in work.iterdir() if f.name != ".git"}
        p.require(p.prepare.sha(files) == p.prepare.frozen()["cases"][key]["candidate"], "wrong input")
        p.require((folder/"receipt").read_bytes() == b"complete\n"
                  and not (folder/"home/auth.json").is_symlink(), "incomplete cleanup")
        with tempfile.TemporaryDirectory() as tmp:
            report = p.report(Path(tmp),monitor.message,role)
        p.require(read(folder/"review.json") == report and p.c.key(report) == r["report_hash"],
                  "changed report")
        path, = monitor.meta
        with path.open() as stream:
            ms, = [e["payload"]["duration_ms"] for line in stream if "task_complete" in line
                   and (e:=json.loads(line))["type"]=="event_msg" and e["payload"].get("type")=="task_complete"]
        rows.append(dict(key=key, role=role, ms=ms, seconds=r["seconds"],
                         tokens=usage["total"], issues=[issue_view(i) for i in report["issues"]]))
    p.require(threads==set(state["threads"]) and seen==state["ledger"]
              and state["total"] == p.c.totals(seen)["total"] < stop, "series mismatch")
    return rows, p.c.totals(seen), len(seen)


def anonymize(rows):
    return sorted([dict(case=r["key"], issue=i, tag=p.c.key([r["key"],i])[:16])
                   for r in rows for i in r["issues"]], key=lambda item:item["tag"])


def score(rows, decisions):
    """Match manually adjudicated findings. Never infer a hit from file/line alone."""
    data = p.prepare.frozen()
    tags = {item["tag"] for item in anonymize(rows)}
    p.require(set(decisions)==tags, "unresolved or stale labels")
    output = []
    for r in rows:
        key = r["key"]
        truth = {fault["id"] for fault in data["cases"][key]["faults"]}
        labels = [decisions[p.c.key([key,i])[:16]] for i in r["issues"]]
        p.require(all(label in truth or label in ("false","extra","unresolved") for label in labels),
                  "wrong case label")
        hits = truth.intersection(labels)
        output.append(dict(case=key,role=r["role"],tokens=r["tokens"],ms=r["ms"],
                           hits=sorted(hits),missed=sorted(truth-hits),
                           duplicate=sum(label in truth for label in labels)-len(hits),
                           false=labels.count("false"), extra=labels.count("extra"),
                           unresolved=labels.count("unresolved")))
    return output


def summarize(rows, decisions):
    scored = score(rows, decisions)
    for result, row in zip(scored,rows):
        result["wall_seconds"] = row["seconds"]
        result["tags"] = [p.c.key([row["key"],i])[:16] for i in row["issues"]]
    groups = {}
    for key in dict.fromkeys(r["case"] for r in scored):
        group = {r["role"]:r for r in scored if r["case"] == key}
        a,b,c = (set(group[role]["hits"]) for role in p.prepare.ROLES)
        groups[key] = dict(added_to_B=sorted(c-b), duplicate_BC=sorted(c&b),
                           added_to_A=sorted((b|c)-a), lost_vs_A=sorted(a-(b|c)))
    return dict(reviews=scored, comparison=groups)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("base",type=Path)
    parser.add_argument("--reveal",action="store_true")
    args = parser.parse_args()
    rows, totals, count = audit(args.base.resolve())
    if args.reveal:
        block = read(args.base/"state.json").get("block", 1)
        labels = "pilot_labels.json" if block == 1 else f"block{block}_labels.json"
        data = summarize(rows, read(p.HERE/labels))
        data.update(usage=totals, responses=count)
    else:
        data = anonymize(rows)
    print(json.dumps(data,ensure_ascii=False,indent=2))
