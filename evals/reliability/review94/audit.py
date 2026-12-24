"""Read-only extraction for the fixed #93 sample. Emit only non-identifying review metrics."""
from datetime import datetime
import csv
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
PILOT = HERE.parent/"pilot93"
sys.path.insert(0, str(HERE.parent/"experiment93"))
import control
import host


def read(path):
    return json.loads(path.read_text())


def require(ok, message):
    if not ok:
        raise ValueError(message)


def turn(path):
    with path.open() as stream:
        end, = [e for line in stream if "task_complete" in line
                and (e := json.loads(line))["type"] == "event_msg"
                and e["payload"].get("type") == "task_complete"]
    duration = end["payload"]["duration_ms"]
    return duration, datetime.fromisoformat(end["timestamp"]).timestamp()


def historic_turn(sessions, data):
    date = (data.get("started") or data["start"])[:10].replace("-", "/")
    thread = data.get("thread") or data["id"]
    path, = (sessions/date).glob("*"+thread+".jsonl")
    return turn(path)


def evidence(work):
    folder = work/".agents/deliver"
    state = read(folder/"state.json")
    for event in state["journal"]:
        if event["type"] not in ("review", "spec_review"):
            continue
        ev = event["evidence"]
        rev = event["revision"]-1
        docs = []
        for role in ev["reviewers"]:
            doc = read(folder/"reports"/f"{state['flow_id']}-{rev}-{role}.json")
            require(doc["reviewer"] == role, "wrong reviewer")
            if role != "deliver-spec-linter":
                require(doc["revision"] == rev and doc["flow_id"] == state["flow_id"]
                        and doc["snapshot"] == ev["snapshot"] and doc["spec_hash"] == ev["spec_hash"]
                        and doc["diff_base"] == ev["base"], "wrong artifact")
            docs.append(doc)
        signed = docs
        if event["type"] == "review" and len(docs) > 1:
            merged = read(folder/"reports"/f"merged-{rev}.json")
            require(merged["merged_from"] == ev["reviewers"], "wrong pair")
            signed = [merged]
        require(control.key(signed) == ev["reports_hash"], "changed report")
        yield from docs


def no_findings(doc):
    # This audit covers only the archived no-objection reports.
    require(doc["verdict"] == "NO_OBJECTIONS" and doc["issues"] == []
            and not doc.get("deviations"), "new findings require manual adjudication")


def paired(first, extra, labels):
    a, b, truth = map(set, (first, extra, labels))
    return dict(first=len(a & truth), second=len(b & truth), duplicate=len(a & b & truth),
                added=len((b-a) & truth), missed_first=len(truth-a), missed_pair=len(truth-a-b),
                false_first=len(a-truth), false_second=len(b-truth))


def audit(base, legacy, pilot, sessions):
    with (PILOT/"tasks.tsv").open() as stream:
        sizes = {r["id"]: r["size"] for r in csv.DictReader(stream, delimiter="\t")}
    rows = []
    historical = read(PILOT/"series.json")["attempts"]
    incident, = [a for a in historical if a["name"] == "02-full"]
    require(incident["solved"] is False and incident["missed_defects"] == 1
            and incident["review"] == "NO_OBJECTIONS", "recheck incident label")

    def add(source, name, doc, tokens, timing):
        no_findings(doc)
        role = doc["reviewer"].removeprefix("deliver-")
        # Independent label from series-stop02.md, reproduced by check_02_duplicate.py.
        missed = None
        if role == "correctness-reviewer" and source == "series26":
            missed = 0  # frozen acceptance only, no blind defect denominator
        elif role == "correctness-reviewer" and source == "series24":
            missed = next(a["missed_defects"] for a in historical if a["name"] == name)
        rows.append(dict(source=source, task=name, size=sizes[name[:2]], role=role,
                         tokens=tokens, ms=timing[0] if timing else None,
                         accepted=0, false=0, duplicate=0, fixed=0, missed_confirmed=missed,
                         tokens_per_unique_confirmed=None))

    state = read(base/"state.json")
    require(len(state["results"]) == 13 and not state["active"], "expected completed series")
    for result in state["results"]:
        name = result["id"]
        if name.endswith("-plain"):
            continue
        folder = base/"hosts"/name
        monitor = host.Monitor(folder, state["policy"]["model"], len(list(folder.glob("*events.jsonl"))))
        monitor.scan(final=True)
        require(control.totals(monitor.ledger) == result["usage"]
                and all(state["ledger"][k] == v for k,v in monitor.ledger.items()), "usage mismatch")
        work, = (base/"runs"/name/".agents/worktrees").glob("*")
        for doc in evidence(work):
            role = doc["reviewer"]
            if role == "deliver-spec-linter":
                add("series26", name, doc, 0, None)
                continue
            aliases = {"deliver-correctness-reviewer": {"review", "reviewer"},
                       "deliver-spec-reviewer": {"spec_review"}}[role]
            (path, meta), = [(p, m) for p, m in monitor.meta.items()
                             if (m.get("agent_path") or "").split("/")[-1] in aliases]
            tokens = control.totals(monitor.by_thread[meta["id"]])["total"]
            add("series26", name, doc, tokens, turn(path))

    pair = {}
    findings = {}
    for trial in historical:
        name = trial["name"]
        case, mode = name.split("-")
        if mode == "plain":
            continue
        work, = (legacy/case/mode/".agents/worktrees").glob("*")
        for doc in evidence(work):
            role = doc["reviewer"]
            if role == "deliver-spec-linter":
                add("series24", name, doc, 0, None)
                continue
            aliases = {"deliver-correctness-reviewer": {"review", "reviewer", "correctness"},
                       "deliver-code-reviewer": {"code"}, "deliver-spec-reviewer": {"spec_review", "spec"}}[role]
            data, = [v for k,v in trial["roles"].items() if k.split("/")[-1] in aliases]
            timing = historic_turn(sessions, data)
            add("series24", name, doc, data["total"], timing)
            if name == "02-full" and role != "deliver-spec-reviewer":
                pair[role] = timing
                findings[role] = doc["issues"]

    summary = read(PILOT/"final.json")
    for name in ("13-light", "13-full", "17-light", "17-full", "20-full"):
        work, = (pilot/"r"/name/".agents/worktrees").glob("*")
        doc = read(work/".agents/deliver/reports/review-1.json")
        require(doc["reviewer"] == "deliver-correctness-reviewer"
                and read(work/".agents/deliver/state.json")["gates"]["gate_b"] == "waiting",
                "unexpected pilot review")
        if name == "13-light":
            # pilot.md provides only the review subtotal for the interrupted first budget.
            add("pilot24", name, doc, 51363, None)
        else:
            key, = [k for k in summary["attempts"][name]["roles"] if "review" in k]
            data = summary["roles"][key]
            add("pilot24", name, doc, data["total"], historic_turn(sessions, data))

    first = pair["deliver-correctness-reviewer"]
    second = pair["deliver-code-reviewer"]
    require(second[1]-second[0]/1000 >= first[1]-first[0]/1000, "unexpected order")
    extra_ms = round(max(0, second[1]-first[1])*1000)
    old = read(HERE.parent/"holdout.json")
    return dict(reviews=rows, pair24=dict(added_wall_ms=extra_ms,
                **paired(findings["deliver-correctness-reviewer"],
                         findings["deliver-code-reviewer"], ["same-name-check"])),
                sample42=[paired(c["first"], c["extra"], c["defects"]) for c in old])


if __name__ == "__main__":
    print(json.dumps(audit(*[Path(a).resolve() for a in sys.argv[1:]]), indent=2))
