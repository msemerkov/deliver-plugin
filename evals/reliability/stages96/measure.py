"""Reconcile #93 journals. Export aggregate costs, never prompts or identifiers."""
from datetime import datetime
import json
from pathlib import Path
import sys

from replay import HERE, work
import audit_series
import control
import host

sys.path.insert(0, str(HERE.parent/"review94"))
from audit import evidence, no_findings, require


def seconds(timestamp):
    return datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp()


def measure(base):
    trials, totals = audit_series.audit(base)
    state = json.loads((base/"state.json").read_text())
    require([t["id"] for t in trials] == control.QUEUE and not state["active"], "incomplete series")
    result = {}
    for trial in trials:
        name = trial["id"]
        row = result[name] = dict(passed=trial["ok"], tokens=trial["tokens"],
                                  cli_ms=round(1000*trial["cli"]), responses=trial["responses"])
        if name.endswith("plain"):
            continue
        root = work(base, name)
        flow = json.loads((root/".agents/deliver/state.json").read_text())
        require(flow["spec_order"] == "tests-first", "unexpected order")
        for doc in evidence(root):
            no_findings(doc)
        journal = flow["journal"]
        at = {e["step"]: seconds(e["at"]) for e in journal}
        require(len(at) == len(journal), "unexpected retry")
        require((flow["step"] == "gate_b") == trial["ok"], "gate mismatch")
        if "red" in at:
            red, = [e["evidence"]["checks"]["test"] for e in journal if e["step"] == "red"]
            require(red["reason"] == "expected_failure" and red["exit"] == 1, "invalid RED")
            row["red_window_s"] = round(at["red"] - at.get("gate_a", at["init"]), 3)
        else:
            require(name == "02-full" and flow["step"] == "red", "missing RED")
        folder = base/"hosts"/name
        m = host.Monitor(folder, state["policy"]["model"], len(list(folder.glob("*events.jsonl"))))
        m.scan(final=True)
        children = row["children"] = {}
        for path, meta in m.meta.items():
            events = [json.loads(line) for line in path.read_text().splitlines()
                      if "task_complete" in line or "token_usage_record" in line]
            ends = [e for e in events if e["type"] == "event_msg"
                    and e["payload"].get("type") == "task_complete"]
            ledger = m.by_thread[meta["id"]]
            if meta["id"] != m.root:
                role = meta["agent_path"].split("/")[-1]
                role = {"impl": "implementer", "review": "reviewer"}.get(role, role)
                require(role not in children and len(ends) == 1, "unexpected worker")
                children[role] = dict(tokens=control.totals(ledger)["total"],
                                      ms=ends[0]["payload"]["duration_ms"])
                continue
            row["leader"] = control.totals(ledger)["total"]
            if name.endswith("full"):
                require(len(ends) == 3 and seconds(ends[0]["timestamp"]) < at["init"]
                        <= at["spec"] <= at["spec_review"] <= seconds(ends[1]["timestamp"])
                        <= at["gate_a"], "spec outside second turn")
                spec = ends[1]["payload"]
                keys = {control.key(e["payload"]["response_id"]) for e in events
                        if e["type"] == "token_usage_record" and e["payload"]["turn_id"] == spec["turn_id"]}
                require(keys and keys <= ledger.keys(), "missing spec usage")
                row["spec_turn"] = dict(leader=control.totals({k: ledger[k] for k in keys})["total"],
                                        ms=spec["duration_ms"],
                                        to_gate_s=round(at["gate_a"]-at["spec_review"], 3))
        require(row["leader"] + sum(d["tokens"] for d in children.values()) == row["tokens"],
                "incomplete costs")
    require(sum(r["tokens"] for r in result.values()) == totals["total"], "unreconciled total")
    return result


if __name__ == "__main__":
    print(json.dumps(measure(Path(sys.argv[1]).resolve()), indent=2))
