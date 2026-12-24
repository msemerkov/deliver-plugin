"""Offline sensitivity analysis. Keep the primary score missing for an invalid control."""
import argparse
import fcntl
import json
from pathlib import Path
import shutil
import tempfile

import block13 as b
from grade13 import EXTRA, MUTATIONS, detected, run_tests
from audit13 import audit


def revised(source):
    old='        finished = utc(evidence["completed_at"])'
    b.require(source.splitlines().count(old)==1,"unknown control")
    return source.replace(old,'''        try:
            finished = utc(evidence["completed_at"])
        except (ValueError, OverflowError, AttributeError, TypeError):
            finished = cutoff''')


def probe(base,v):
    work=b.wt(base,v)
    s=b.read(base/"state.json")
    b.require(s["reference"]==b.c.key((base/"reference.py").read_text()),"control changed")
    raw=(base/"reference.py").read_text()
    fixed=revised(raw)
    frozen,_=b.c.grade(base/"13","13",work,s["original"])
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp).resolve()/"copy"
        shutil.copytree(base/"13/input",root)
        target=root/b.PRODUCT
        shutil.copyfile(work/b.PRODUCT,target)
        shutil.copyfile(b.OLD/"checks13.py",root/"tests/engine/checks13.py")
        (root/"tests/engine/extra.py").write_text(EXTRA)
        extra=not detected(run_tests(root,"checks13.Cutoff","extra.Negative"))
        shutil.copyfile(work/b.TEST,root/b.TEST)
        b.require(not detected(run_tests(root,"discover")),"candidate not green")
        target.write_text(raw)
        result=run_tests(root,"discover")
        errors=[l for l in result.stderr.splitlines() if l.startswith("ERROR: ")]
        if errors:
            b.require(result.returncode==1 and "FAIL: " not in result.stderr and
                      all("completion" in l for l in errors) and
                      result.stderr.count("ValueError: Invalid isoformat string:")+
                      result.stderr.count("AttributeError: 'int' object has no attribute 'replace'")==len(errors),
                      "unrelated control failure")
        else:
            b.require(not detected(result),"original control failed assertion")
        target.write_text(fixed)
        b.require(not detected(run_tests(root,"discover")),"revised control failed")
        hits=[]
        for label,old,new in MUTATIONS["13"]:
            if label=="ignore_sha":
                old='evidence.get("sha") == pushed_sha'
            b.require(fixed.count(old)==1,"mutation drift")
            target.write_text(fixed.replace(old,new))
            if detected(run_tests(root,"discover")):
                hits.append(label)
        return dict(frozen=frozen,extra=extra,control_errors=len(errors),
                    supplemental_hits=hits,reference=b.c.key(fixed))


def recover(base,v):
    with (base/"lock").open("a") as lease:
        fcntl.flock(lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
        s=b.read(base/"state.json")
        b.require(s["status"]=="received" and b.QUEUE[s["index"]]==v+"V" and
                  v in ("B","C","D") and len(s["done"])==s["index"]+1,"not recoverable")
        result=audit(base)["variants"][v]
        if result["verdict"]=="OBJECTIONS":
            flow=b.read(b.data(base,v)/"state.json")
            last=flow["journal"][-1]
            report,=(b.data(base,v)/"reports").glob("*-deliver-correctness-reviewer.json")
            b.require(result["step"] in ("implement","tests") and last["step"]=="review"
                      and last["evidence"]["verdict"]=="OBJECTIONS" and result["issues"]>0
                      and last["evidence"]["reports_hash"]==b.c.key([b.read(report)])
                      and flow["gates"]["gate_b"]=="pending" and not flow.get("pushed_sha"),
                      "unverified objection")
            p=probe(base,v)
            s["grades"][v]=dict(frozen=p["frozen"],extra=p["extra"],accepted=False,
                                hits=None,incomplete="review_objections",
                                control_errors=p["control_errors"],supplemental_hits=p["supplemental_hits"])
            s["index"]+=1
            s["status"]="ready"
            b.save(base,s)
            return
        b.require(result["step"]=="gate_b" and result["verdict"]=="NO_OBJECTIONS"
                  and not b.engine(base,v,"evidence")["blockers"],"gate evidence")
        p=probe(base,v)
        b.require(p["control_errors"] and p["frozen"] and p["extra"],"unexpected assessment")
        s["grades"][v]=dict(frozen=True,extra=True,accepted=None,hits=None,
                            incomplete="control_error",**{k:p[k] for k in ("control_errors","supplemental_hits")})
        s["index"]+=1
        s["status"]="ready"
        b.save(base,s)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("base",type=Path)
    parser.add_argument("--recover",choices=["B","C","D"])
    args=parser.parse_args()
    base=args.base.resolve()
    if args.recover:
        recover(base,args.recover)
    else:
        print(json.dumps({v:probe(base,v) for v in b.read(base/"state.json")["grades"]},indent=2))
