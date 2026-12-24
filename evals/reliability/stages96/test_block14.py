"""No paid calls. Invoke with P96_LOCAL=1 for the loopback transport."""
import os
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import block14 as b
from loopback import endpoint


def response(job):
    if job.endswith("S"):
        return "ACCEPT" if job=="DS" else (b.HERE/"spec14.md").read_text()
    if job.endswith("V"):
        return json.dumps(dict(reviewer="deliver-correctness-reviewer",diff_base="HEAD",
                               verdict="NO_OBJECTIONS",issues=[]))
    if job.endswith("R"):
        return json.dumps(dict(old='interventions = sum(1 for event in state["journal"]',
                               new="interventions = sum(1 for event in events",decision="Use first occurrences."))
    code=f'''    def {b.ID.split(".")[-1]}(self):
        state = sample("single")
        event = state["journal"][-1]
        event.update(type="published", source="operator")
        state["journal"].append(dict(event))
        self.assertEqual(metrics.project(state)["recorded_interventions"], 1, "{b.MARK}")'''
    return json.dumps(dict(methods=code,mapping={k:[b.ID] for k in ("B1","B2","U1")},
                           decision="Check repeated publication."))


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
        for used,total,reason in [(299910,299910,"variant"),(149910,1349910,"block")]:
            m=b.host.Monitor(Path("."),"fixture")
            m.completed=dict(total_tokens=90)
            s=dict(done={},used=dict(A=used),ledger={},total=total)
            with self.assertRaisesRegex(ValueError,reason):
                b.accounted(s,"AS",m)

    def test_queue_and_review_limit(self):
        self.assertEqual(b.QUEUE, "DS DT DR DV BS BR BT BV AS AT AR AV CS CT CR CV EV".split())
        self.assertEqual(sum(b.CAPS.values()), 1350000)
        self.assertEqual(b.LIMIT, 1500000)
        m=b.host.Monitor(Path("."),"fixture")
        m.completed=dict(total_tokens=90)
        with self.assertRaisesRegex(ValueError,"variant"):
            b.accounted(dict(done={},used=dict(E=149910),ledger={},total=149910),"EV",m)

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
                self.assertEqual(s["status"]=="complete",job=="EV")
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
                if job=="DS":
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
            from audit14 import audit
            self.assertEqual(audit(base)["sessions"],16)


class InFlight(unittest.TestCase):
    def test_variant_stop_terminates_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp).resolve()
            folder=b.folder(base,"DS")
            for part in ("work","profile","tmp","home"):
                (folder/part).mkdir(parents=True)
            cli=base/"fixture"
            cli.write_text(f"""#!{b.sys.executable}
import json,signal,time
signal.signal(signal.SIGTERM,signal.SIG_IGN)
print(json.dumps(dict(type="thread.started", thread_id="one")),flush=True)
print(json.dumps(dict(type="turn.completed",usage=dict(input_tokens=80,cached_input_tokens=20,output_tokens=10))),flush=True)
time.sleep(6)
open("late","w").close()
""")
            cli.chmod(0o700)
            state=dict(total=0,used={"D":0},active=None,model="fixture",ledger={},done={})
            with patch.object(b.host,"MAC_CLI",str(cli)), patch.dict(b.CAPS,D=90), \
                    (base/"lock").open("x") as lease:
                with self.assertRaisesRegex(ValueError,"variant stop"):
                    b.launch(base,state,"DS",lease,"offline",type("Server",(),{"server_port":1})())
            self.assertEqual(state["pending"],90)
            self.assertFalse((folder/"work/late").exists())
            self.assertEqual(b.host.artifact(folder,"receipt",1).read_bytes(),b"")
