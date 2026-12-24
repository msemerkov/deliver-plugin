"""No paid calls. Invoke with P96_LOCAL=1 for the loopback transport."""
import os
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import block13 as b
from loopback import endpoint


def response(job):
    if job.endswith("S"):
        return "ACCEPT" if job=="DS" else (b.HERE/"spec13.md").read_text()
    if job.endswith("V"):
        return json.dumps(dict(reviewer="deliver-correctness-reviewer",diff_base="HEAD",
                               verdict="NO_OBJECTIONS",issues=[]))
    if job.endswith("R"):
        old='events[-1].get("type") == "ci"\n            and evidence.get("status")'
        new='events[-1].get("type") in ("ci", "sync_ci")\n            and isinstance(state.get("pushed_sha"), str) and state["pushed_sha"].strip()\n            and evidence.get("status")'
        return json.dumps(dict(old=old,new=new,decision="Check the published SHA."))
    code=f'''    def {b.ID.split(".")[-1]}(self):
        state = sample("late", 5, "ci")
        state.update(step="done", pushed_sha="a"*40, revision=4)
        state["journal"][-1]["type"] = "published"
        state["journal"].append(dict(event_id="4", type="sync_ci", next_step="done",
            at="2026-01-02T10:01:30Z", evidence=dict(status="success", sha="a"*40,
                                                     completed_at="2026-01-01T10:01:20Z")))
        self.assertEqual(metrics.project(state)["seconds"], 20, "{b.MARK}")'''
    return json.dumps(dict(methods=code,mapping={k:[b.ID] for k in ("B1","B2","U1")},
                           decision="Check late observation."))


def mock_gate(base,v):
    assert b.read(base/"state.json")["model"]=="fixture"
    # Only for a throwaway test flow with a fake operator.
    script="""from unittest.mock import patch
from deliver_engine import cli
with patch.object(cli, 'confirm'):
    raise SystemExit(cli.main())
"""
    w=b.wt(base,v)
    view=b.engine(base,v,"next")
    b.run([b.sys.executable,"-B","-c",script,"event","approve","--flow",view["flow_id"],
           "--rev","2","--id","fixture"],w,extra={"PYTHONPATH":str(b.host.runtime(base,b.name(v))/"lib")})


class Block(unittest.TestCase):
    def test_stops(self):
        for used,total,reason in [(1439910,1439910,"variant"),(269910,6029910,"block")]:
            m=b.host.Monitor(Path("."),"fixture")
            m.completed=dict(total_tokens=90)
            s=dict(done={},used=dict(A=used),ledger={},total=total)
            with self.assertRaisesRegex(ValueError,reason):
                b.accounted(s,"AS",m)

    @patch.object(b.host, "MAC_CLI", str(b.HERE / "fixture-cli.sh"))
    def test_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp).resolve()/"trial"
            b.initialize(base,False)
            self.assertEqual(b.read(base/"state.json")["version"], "offline fixture")
            for i,job in enumerate(b.QUEUE):
                s=b.read(base/"state.json")
                b.packet(base,s,job)
                if job=="AV":
                    s["done"][job]=dict(input_hash=b.old_hash(b.folder(base,job)/"work"))
                b.apply(base,s,job,response(job))
                if job.endswith("S"):
                    with self.assertRaises(ValueError):
                        b.verify_gate(base,s,job[0])
                    mock_gate(base,job[0])
                    b.verify_gate(base,s,job[0])
            self.assertEqual(s["status"],"complete")

    @unittest.skipUnless(os.getenv("P96_LOCAL"),"real local CLI")
    def test_loopback(self):
        with tempfile.TemporaryDirectory() as tmp, endpoint() as server:
            base=Path(tmp).resolve()/"trial"
            b.initialize(base,False)
            for job in b.QUEUE:
                server.answer=response(job)
                if job=="AS":
                    with patch.object(b,"settle",return_value=None):
                        b.process(base,"live",server)
                    b.process(base,"recover")
                    with self.assertRaises(ValueError):
                        b.process(base,"recover")
                else:
                    b.process(base,"live",server)
                b.process(base,"apply")
                if job.endswith("S"):
                    mock_gate(base,job[0])
            s=b.read(base/"state.json")
            self.assertEqual((s["total"],server.calls,s["status"]),(17*90,17,"complete"))
