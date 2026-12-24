"""One recorded host intervention after D rejected the prewritten text. No API calls."""
import fcntl
import sys
import block17 as b
from audit17 import audit

REJECTION = ("SPEC.md omits explicit preservation of malformed evidence and completed_at handling, "
             "and required test coverage for one, two, and three flows with repeated events and different causes.")


def amend(base):
    with (base/"lock").open("a") as lease:
        fcntl.flock(lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
        s=b.read(base/"state.json")
        b.require(s["status"]=="received" and b.QUEUE[s["index"]]=="DS" and
                  s["done"]["DS"]["output"]==b.c.key(REJECTION) and
                  s["runtimes"]["D"]==b.c.digest(b.host.runtime(base,"17-D")) and
                  s["reference"]==b.c.key((base/"reference.py").read_text()),"wrong trial")
        audit(base)
        original=(b.HERE/"spec17.md").read_text()
        b.require(original==(b.folder(base,"DS")/"work/SPEC.md").read_text(),"input changed")
        revised=original.replace("latest-snapshot semantics.","latest-snapshot semantics.\n\n"
            "Preserve the existing handling of malformed evidence and completed_at.") \
            .replace("in Measurements","in Measurements covering one, two and three flows with repeated events and different causes")
        b.require(b.engine(base,"D","next")["step"]=="spec","wrong step")
        (b.data(base,"D")/"spec.md").write_text(revised)
        b.event(base,"D","spec")
        now=b.event(base,"D","spec_review")
        b.require(now["step"]=="gate_a","lint objections")
        s["intervention_D"]=dict(rejected=b.c.key(original),amended=b.c.key(revised),reason=REJECTION)
        s["gates"]["D"]=[now[key] for key in ("flow_id","spec_hash","snapshot")]
        b.gate_script(base,"D",now)
        s.update(index=s["index"]+1,status="gate_a")
        b.save(base,s)


if __name__=="__main__":
    amend(b.Path(sys.argv[1]).resolve())
