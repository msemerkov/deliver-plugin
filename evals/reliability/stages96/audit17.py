"""Reconcile trial #96/17 without exposing raw streams or private handles."""
from datetime import datetime
import json
from pathlib import Path
import sys
from xml.etree import ElementTree as ET
import block17 as b


def audit(base):
    state=b.read(base/"state.json")
    done=state["done"]
    b.require(not state["active"] and not state["pending"] and set(done)==set(b.QUEUE[:len(done)]),
              "unfinished turn")
    # Read-only audit of the completed pre-isolation series. Never resume it.
    archived = (state["status"] == "complete" and len(done) == len(b.QUEUE)
                and state["protocol"] == "68b9267eec7f4c62309c1dbc42813382fcab006bcc4df3c37d7e5afb3dfe6d1d")
    b.require(state["original"]==b.c.digest(base/"17") and (archived or state["protocol"]==b.protocol()),
              "changed protocol")
    threads=set()
    seen={}
    groups={}
    for job in b.QUEUE[:len(done)]:
        row=done[job]
        v=job[0]
        if job!="CR":
            b.require(row["thread"] not in threads,"reused thread")
            threads.add(row["thread"])
        else:
            b.require(row["thread"]==done["CT"]["thread"],"lost C history")
        if job!="CT" or "CR" not in done:
            m=b.scan(base,job,state)
            m.scan(final=True)
            b.require(b.c.key(m.root)==row["thread"] and b.c.key(m.message)==row["output"],
                      "changed response")
            ids=set(row["ids"])
            if job=="CR":
                ids.update(done["CT"]["ids"])
            b.require(ids==m.ledger.keys() and all(state["ledger"][i]==e for i,e in m.ledger.items()),
                      "ledger mismatch")
            b.require(b.old_hash(m.folder/"work")==row["input_hash"],"input drift")
        delta={key:state["ledger"][key] for key in row["ids"]}
        b.require(b.c.totals(delta)==row["usage"] and seen.keys().isdisjoint(delta),"duplicate charge")
        seen.update(delta)
        g=groups.setdefault(v,dict(tokens=0,cli_ms=0,roles={}))
        g["tokens"]+=row["usage"]["total"]
        g["cli_ms"]+=row["ms"]
        g["roles"][job[1]]=dict(ms=row["ms"],**{k:row["usage"][k] for k in ("total","new","cached","output")})
    b.require(seen==state["ledger"] and b.c.totals(seen)["total"]==state["total"]<b.STOP,
              "block usage")
    for v,g in groups.items():
        b.require(g["tokens"]==state["used"][v]<b.CAPS[v],"cap mismatch")
        if v=="E":
            b.require(done["AV"]["input_hash"]==done["EV"]["input_hash"],"changed E")
        else:
            flow=b.read(b.data(base,v)/"state.json")
            if v=="D" and "intervention_D" in state:
                change=state["intervention_D"]
                b.require(change["rejected"]==b.c.key((b.folder(base,"DS")/"work/SPEC.md").read_text())
                          and change["amended"]==b.c.key((b.data(base,v)/"spec.md").read_text())
                          and done["DS"]["output"]==b.c.key(change["reason"]),
                          "unverified host intervention")
                g["spec_amendment"]=change
            g.update(step=flow["step"],cycles=flow["cycles"],order=flow["spec_order"])
            at={r["step"]:datetime.fromisoformat(r["at"]) for r in flow["journal"]}
            if "gate_a" in at:
                g["gate_wait_s"]=round((at["gate_a"]-at["spec_review"]).total_seconds(),3)
            if v in state.get("grades",{}):
                rejected=state["grades"][v].get("incomplete")=="review_objections"
                if rejected:
                    b.require(flow["step"] in ("implement","tests") and
                              flow["journal"][-1]["evidence"]["verdict"]=="OBJECTIONS" and
                              state["grades"][v]["accepted"] is False,"invalid failed review")
                else:
                    b.require(flow["step"]=="gate_b","unexpected state")
                b.require(not flow.get("pushed_sha"),"unexpected publication")
                g["checks"]=state["grades"][v]
                b.require(flow["gates"]["gate_a"]=="approved" and flow["gates"]["gate_b"]==("pending" if rejected else "waiting"),
                          "missing gate")
                work=b.wt(base,v)
                original=(base/"17/input"/b.TEST).read_text()
                before,after=original.split("    def test_ratios(")
                actual=(work/b.TEST).read_text()
                b.require(actual.startswith(before) and actual.endswith("    def test_ratios("+after),
                          "original tests modified")
                proof=flow["last_checks"]["test"]
                report=ET.parse(work/proof["report"]).getroot()
                tests=[node.attrib["classname"]+"."+node.attrib["name"]
                       for node in report.iter("testcase")]
                b.require(proof["exit"]==0 and b.ID in tests and len(set(tests))==len(tests),
                          "invalid GREEN")
                g["green_methods"]=len(tests)
                b.require(("red" in at)==(v!="B"),"wrong test order")
                g["red"]="retrospective" if v=="B" else "before_implementation"
                if v=="B":
                    retro=ET.parse(base/"retro.xml").getroot()
                    case,=retro.iter("testcase")
                    b.require(case.attrib["classname"]+"."+case.attrib["name"]==b.ID
                              and case.find("failure") is not None, "missing retrospective RED")
        if v+"V" in done and (b.folder(base,v+"V")/"review.json").exists():
            doc=b.read(b.folder(base,v+"V")/"review.json")
            g.update(verdict=doc["verdict"],issues=len(doc["issues"]))
    return dict(status=state["status"],tokens=state["total"],responses=len(seen),
                sessions=len(threads),model=state["model"],cli=state["version"],variants=groups)


if __name__=="__main__":
    print(json.dumps(audit(Path(sys.argv[1]).resolve()),indent=2))
