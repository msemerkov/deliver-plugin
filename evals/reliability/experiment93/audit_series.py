"""Read-only reconciliation of completed host trials, without printing session data."""
from datetime import datetime
import json
import re
from pathlib import Path
import statistics
import sys

import control
import host


def audit(base):
    state = json.loads((base/"state.json").read_text())
    ledger = {}
    rows = []
    for trial in state["results"]:
        name = trial["id"]
        folder = base/"hosts"/name
        turns = len(list(folder.glob("*events.jsonl")))
        monitor = host.Monitor(folder, state["policy"]["model"], turns)
        monitor.scan(final=True)
        if control.totals(monitor.ledger) != trial["usage"] or ledger.keys() & monitor.ledger.keys():
            raise ValueError("unreconciled trial " + name)
        ledger.update(monitor.ledger)
        path, = [p for p, meta in monitor.meta.items() if meta["id"] == monitor.root]
        times = []
        with path.open() as stream:
            for line in stream:
                if "task_complete" in line:
                    event = json.loads(line)
                    if event["type"] == "event_msg" and event["payload"]["type"] == "task_complete":
                        times.append(event["payload"]["duration_ms"])
        if len(times) != turns:
            raise ValueError("turn mismatch " + name)
        reads = []
        for output in sorted(folder.glob("*events.jsonl")):
            with output.open() as stream:
                for line in stream:
                    event = json.loads(line)
                    item = event.get("item", {})
                    if event["type"] == "item.completed" and item.get("type") == "command_execution":
                        cmd = item["command"]
                        if re.search(r"\b(cat|head|tail|rg|grep|sed -n) ", cmd):
                            reads.append(cmd)
        gate = None
        if not name.endswith("plain"):
            path, = (base/"runs"/name/".agents/worktrees").glob("*/.agents/deliver/state.json")
            flow = json.loads(path.read_text())
            if flow["step"] == "gate_b":
                start = getattr((folder/"events.jsonl").stat(), "st_birthtime", None)
                if start:
                    gate = round(datetime.fromisoformat(flow["journal"][-1]["at"]).timestamp()-start, 1)
        rows.append(dict(id=name, gate=gate, reads=len(reads), repeats=len(reads)-len(set(reads)), ok=trial["passed"], tokens=trial["usage"]["total"],
                         cli=sum(times)/1000, elapsed=trial["seconds"], responses=len(monitor.ledger)))
    if not state["active"] and ledger != state["ledger"]:
        raise ValueError("series ledger mismatch")
    return rows, control.totals(ledger)


def summary(rows):
    passed = sum(r["ok"] for r in rows)
    result = dict(n=len(rows), passed=passed, responses=sum(r["responses"] for r in rows))
    result["reads"] = [sum(r[k] for r in rows) for k in ("repeats", "reads")]
    # With at most 13 attempts, the nearest-rank 95th percentile is the maximum.
    for field in ("tokens", "cli", "elapsed"):
        data = [r[field] for r in rows]
        result[field] = [round(x, 3) for x in (sum(data), statistics.median(data), max(data))]
    result["per_success"] = round(result["tokens"][0]/passed, 2) if passed else None
    return result


if __name__ == "__main__":
    rows, totals = audit(Path(sys.argv[1]).resolve())
    for r in rows:
        print(r["id"], r["tokens"], r["cli"], round(r["elapsed"], 1), r["responses"], r["gate"])
    print("total", totals, summary(rows))
    for mode in ("plain", "light", "full"):
        for label, cases in [("all", control.CASES), ("patch", ("14", "13", "17")),
                             ("targeted", ("13", "20", "17"))]:
            group = [r for r in rows if r["id"].endswith(mode) and r["id"][:2] in cases]
            if group:
                print(mode, label, summary(group))
