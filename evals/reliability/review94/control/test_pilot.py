"""No model credentials or external endpoints. Set P94_OFFLINE_CLI=1 for macOS integration."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import pilot as p
from loopback import endpoint


class Pilot(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()/"trial"

    def test_bounds(self):
        s = dict(total=0, ledger={}, threads=[])
        m = p.host.Monitor(self.base, "fixture")
        m.root = "thread"
        m.ledger = {"a": ["id", "leader", 10, 70, 10]}
        m.by_thread[m.root] = m.ledger
        m.completed = {"total_tokens": 90}
        self.assertIsNone(p.stop_reason(s,m,91))
        self.assertEqual(p.stop_reason(s,m,90), "session_stop")
        m.completed["total_tokens"] = 91
        self.assertEqual(p.stop_reason(s,m,91), "session_stop")
        s["total"] = p.STOP-91
        self.assertEqual(p.stop_reason(s,m,150000), "block_stop")
        s.update(total=0, threads=[p.c.key("thread")])
        self.assertEqual(p.stop_reason(s,m,150000), "reused_session")
        s.update(threads=[], ledger=m.ledger)
        self.assertEqual(p.stop_reason(s,m,150000), "duplicate_response")
        self.assertEqual(len(p.plan()),9)

    def test_reduced_budgets(self):
        self.assertEqual(p.policy(2),(675000,750000))
        self.assertEqual(sum(r[2] for r in p.plan(2)),675000)
        self.assertEqual(p.policy(3),(675000,750000))
        self.assertEqual([job[2] for job in p.plan(3)], [75000]*9)
        self.assertEqual(p.policy(4), (675000, 750000))
        self.assertEqual([job[2] for job in p.plan(4)], [75000]*9)
        for block in (0,5):
            with self.assertRaises(ValueError):
                p.plan(block)
        for old in (1,2,3):
            with self.assertRaisesRegex(ValueError, "restricted"):
                p.run(self.base, block=old, live=True)
        s = dict(block=4,total=0,ledger={},threads=[])
        m = p.host.Monitor(self.base, "fixture")
        m.completed = {"total_tokens":74999}
        self.assertIsNone(p.stop_reason(s,m,75000))
        m.completed["total_tokens"] = 75000
        self.assertEqual(p.stop_reason(s,m,75000),"session_stop")
        s.update(total=600000)
        self.assertEqual(p.stop_reason(s,m,75000),"block_stop")
        m.completed["total_tokens"] = 75001
        self.assertEqual(p.stop_reason(s,m,75000),"block_stop")

    def test_abort(self):
        with self.assertRaises(ValueError):
            p.run(self.base)
        self.assertFalse(self.base.exists())
        self.base.mkdir()
        with self.assertRaises(FileExistsError):
            p.run(self.base, server=object())

    def test_report(self):
        self.base.mkdir()
        doc = dict(reviewer=p.reviewer("rules"), diff_base="HEAD", verdict="OBJECTIONS",issues=[])
        with self.assertRaises(subprocess.CalledProcessError):
            p.report(self.base,json.dumps(doc),"rules")
        with self.assertRaises(ValueError):
            p.report(self.base,json.dumps(doc),"combined")


@unittest.skipUnless(os.getenv("P94_OFFLINE_CLI")=="1", "requires CLI sandbox + loopback")
class Integration(Pilot):
    def test_isolation(self):
        b = self.base
        folder = b/"01"
        folder.mkdir(parents=True)
        for name in ("tmp","profile","home"):
            (folder/name).mkdir()
        work = folder/"work"
        p.prepare.export("summit",work)
        (b/"state.json").write_text("private")
        (folder/"home/auth.json").write_text("fake")
        (folder/"events.jsonl").write_text("private")
        (b/"02").mkdir()
        (b/"02/review.json").write_text("private")
        (work/"link").symlink_to(b/"state.json")
        probe = """
from pathlib import Path
import sys, subprocess, socket
assert Path("SPEC.md").read_text()
assert b"product.py" in subprocess.check_output(["git","--no-optional-locks","diff","HEAD"])
subprocess.run([sys.executable,"-B","-m","unittest","discover"],check=True)
for path in ("../../state.json","../home/auth.json","../events.jsonl","../../02/review.json","link",*sys.argv[2:]):
    try: Path(path).read_bytes()
    except PermissionError: continue
    raise AssertionError(path)
for path in ("product.py","new","../new"):
    try: Path(path).open("a").close()
    except PermissionError: continue
    raise AssertionError(path)
with socket.socket() as sock:
    sock.settimeout(1)
    assert sock.connect_ex(("127.0.0.1",int(sys.argv[1]))) != 0
"""
        with endpoint() as server:
            subprocess.run([p.host.MAC_CLI,"sandbox",*p.permissions(work),"--",p.host.PYTHON,"-B",
                            "-c",probe,str(server.server_port),p.prepare.LOCK,p.HERE/"cases.py"],
                           cwd=work, env=p.environment(folder),check=True,timeout=20)

    def test_nine(self):
        with endpoint() as server:
            s = p.run(self.base, block=4, server=server)
            import reconcile
            rows, usage, n = reconcile.audit(self.base)
            self.assertEqual((len(rows),usage["total"],n),(9,810,9))
            self.assertEqual([r["key"] for r in rows], ["harbor"]*3+["cedar"]*3+["summit"]*3)
            self.assertEqual((s["stop"],s["limit"]),(675000,750000))
            self.assertTrue(all(r["cap"] == 75000 for r in s["results"]))
            self.assertEqual((server.calls, len(set(s["threads"])),s["total"],s["status"]),
                             (9,9,810,"review_required"))

    def test_cap(self):
        with endpoint() as server, patch.object(p,"policy",return_value=(90,100)), patch.object(p,"plan",return_value=[("harbor","combined",90)]):
            with self.assertRaisesRegex(ValueError,"block_stop"):
                p.run(self.base,block=4,server=server)
            self.assertEqual(json.loads((self.base/"state.json").read_text())["pending"],90)

    def test_disconnect(self):
        with endpoint() as server:
            server.stall = True
            with self.assertRaisesRegex(ValueError,"timeout"):
                p.run(self.base,block=4,server=server,stale=4)
            self.assertTrue(server.disconnected.wait(3))
            self.assertFalse((self.base/"02").exists())


class InFlight(unittest.TestCase):
    def test_limit_cuts_off_live_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            for name in ("work", "profile", "tmp", "home"):
                (folder/name).mkdir()
            state = dict(total=0,ledger={},threads=[])
            script = """
import json, time, signal
signal.signal(signal.SIGTERM,signal.SIG_IGN)
print(json.dumps(dict(type="thread.started", thread_id="one")),flush=True)
print(json.dumps(dict(type="turn.completed", usage=dict(input_tokens=80,cached_input_tokens=20,output_tokens=10))),flush=True)
time.sleep(5)
open("late","w").close()
"""
            with (folder/"lock").open("x") as lease:
                start = p.time.monotonic()
                with self.assertRaisesRegex(ValueError, "session_stop"):
                    p.observe(folder, lease, [p.sys.executable,"-B","-c",script],
                              p.host.Monitor(folder,"fixture"), None,state,90,lambda: None)
                self.assertLess(p.time.monotonic()-start,4)
                self.assertEqual(state["pending"],90)
                self.assertFalse((folder/"work/late").exists())
                self.assertEqual((folder/"receipt").read_bytes(), b"")


class Scoring(unittest.TestCase):
    def test_blind_labels(self):
        import reconcile as r
        issue = dict(location="product.py:2", summary="a", fix="b")
        rows = [dict(key="quartz",role="combined",tokens=1,ms=1,issues=[issue,issue])]
        view = r.anonymize(rows)
        self.assertNotIn("combined",json.dumps(view))
        tag = view[0]["tag"]
        with self.assertRaises(ValueError):
            r.score(rows,{})
        with self.assertRaises(ValueError):
            r.score(rows,{tag:"dune-rules"})
        verdict, = r.score(rows,{tag:"quartz-logic"})
        self.assertEqual((verdict["duplicate"],verdict["missed"]),(1,[]))
        verdict, = r.score(rows,{tag:"false"})
        self.assertEqual((verdict["false"],verdict["missed"]),(2,["quartz-logic"]))


class Comparison(unittest.TestCase):
    def test_paired_cost_and_overlap(self):
        from compare_blocks import compare, HERE
        block = json.loads((HERE/"pilot_results.json").read_text())
        result = compare(block)
        self.assertEqual(result["A"]["tokens_per_hit"],52977.5)
        pair = result["B+C"]
        self.assertEqual((pair["duplicate"],pair["unique"],pair["tokens_per_hit"]),(1,2,103827))
        self.assertEqual(pair["ideal_parallel_ms"],46856)
        with self.assertRaisesRegex(ValueError,"repeated assignment"):
            compare(block,block)
        block["usage"]["total"] -= block["reviews"].pop()["tokens"]
        with self.assertRaisesRegex(ValueError,"incomplete triple"):
            compare(block)

    def test_third_summary(self):
        from compare_blocks import summary, HERE
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name in ("pilot_results.json", "block2_results.json"):
                (folder/name).write_bytes((HERE/name).read_bytes())
            previous = summary(folder)
            self.assertNotIn("third", previous)
            rows = [dict(case=k, role=r, tokens=90, hits=[], missed=[
                f["id"] for f in p.prepare.frozen()["cases"][k]["faults"]],
                ms=1, wall_seconds=0.1, duplicate=0, false=0, extra=0, unresolved=0)
                for k, r, _ in p.plan(3)]
            (folder/"block3_results.json").write_text(json.dumps(
                dict(reviews=rows, usage=dict(total=810))))
            result = summary(folder)
            self.assertEqual(result["third"]["A"]["missed"], 3)
            self.assertEqual(result["cumulative"]["B+C"]["tokens"],
                             previous["cumulative"]["B+C"]["tokens"] + 540)
            self.assertEqual(set(result["by_size"]), {"S", "M", "L"})
            for role, totals in result["cumulative"].items():
                for field in ("tokens", "missed", "unique", "duplicate", "cli_ms"):
                    self.assertEqual(sum(group[role][field] for group in result["by_size"].values()),
                                     totals[field])
            self.assertEqual(result["by_size"]["S"]["A"]["missed"], 2)
            rows = [dict(case=k, role=r, tokens=90, hits=[], missed=[
                f["id"] for f in p.prepare.frozen()["cases"][k]["faults"]],
                ms=1, wall_seconds=0.1, duplicate=0, false=0, extra=0, unresolved=0)
                for k, r, _ in p.plan(4)]
            (folder/"block4_results.json").write_text(json.dumps(
                dict(reviews=rows, usage=dict(total=810))))
            final = summary(folder)
            self.assertEqual(final["fourth"]["A"]["missed"], 4)
            self.assertEqual(final["by_size"]["M"]["A"]["missed"], 2)
            self.assertEqual(final["cumulative"]["B+C"]["tokens"],
                             result["cumulative"]["B+C"]["tokens"] + 540)
