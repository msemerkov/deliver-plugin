"""Offline POSIX process tests and opt-in real CLI against a local SSE endpoint."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import control as c
import host
from deliver_engine import core, store
from loopback import endpoint


class Host(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.seed = Path(tmp.name).resolve()/"seed"
        c.command(cls.seed, "init")

    def trial(self, cap=150, stop=200, full=50):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()/"series"
        shutil.copytree(self.seed, base)
        policy = dict(limit=stop+100, stop=stop, model="fixture", caps=dict(plain=40, full=full, light=cap))
        (base/"policy.json").write_text(json.dumps(policy))
        return base

    @unittest.skipUnless(os.getenv("P93_CODEX_LOOPBACK"), "requires explicit loopback CLI path")
    def test_real_cli(self):
        roots = set()
        with endpoint() as server:
            for cap, status in [(150, "active"), (80, "attempt_budget_stop")]:
                base = self.trial(cap)
                report = host.run(base, "14-light", binary=os.environ["P93_CODEX_LOOPBACK"],
                                  server=server, stale=25)
                folder = base/"hosts/14-light"
                self.assertEqual(report["status"], status, (report, (folder/"stderr").read_text()[-400:]))
                self.assertEqual(report["usage"]["roles"], {"leader": 90})
                self.assertEqual(report["usage"]["cached"], 20)
                roots.add(json.loads((folder/"events.jsonl").read_text().splitlines()[0])["thread_id"])
            self.assertEqual(server.calls, 2)
            self.assertEqual(len(roots), 2)
            server.stall = True
            report = host.run(self.trial(), "14-light", binary=os.environ["P93_CODEX_LOOPBACK"],
                              server=server, stale=4)
            self.assertEqual(report["status"], "telemetry_stale")
            self.assertTrue(server.disconnected.wait(2))
            self.assertEqual(server.calls, 3)

    @unittest.skipUnless(os.getenv("P93_CODEX_LOOPBACK"), "requires explicit loopback CLI path")
    def test_real_resume(self):
        base = self.trial(stop=400, full=350)
        state = json.loads((base/"state.json").read_text())
        state["results"] = [dict(id=name, passed=False, usage={"total": 0}) for name in c.QUEUE[:2]]
        c.atomic(base/"state.json", state)
        with endpoint() as server:
            def turn(**kwargs):
                return host.run(base, "14-full", binary=os.environ["P93_CODEX_LOOPBACK"],
                                server=server, stale=15, **kwargs)
            server.answer = "Question?\nP93_WAIT intake"
            report = turn()
            for index, stage in enumerate(("intake", "gate_a"), 1):
                self.assertEqual(report["host"], "waiting", report)
                self.assertEqual(report["pending"]["stage"], stage)
                request = report["pending"]["request"]
                with self.assertRaises(ValueError):
                    turn(request=request, reply=" ")
                with self.assertRaises(ValueError):
                    turn(request="wrong", reply="fixture")
                if index == 1:
                    server.before_answer = lambda: self.gate_fixture(base)
                else:
                    server.before_answer = None
                    spec = base/"runs/14-full/.agents/worktrees/branch/.agents/deliver/spec.md"
                    with self.assertRaises(ValueError):
                        turn(request=request, reply="free text is not a decision")
                    self.decide_fixture(base, "reject")
                    spec.write_text("changed")
                    with self.assertRaises(ValueError):
                        turn(request=request, reply="stale")
                    spec.write_text("draft")
                server.answer = "P93_WAIT gate_a" if index == 1 else "OK"
                report = turn(request=request, reply="Synthetic feedback, no authorization")
                self.assertEqual(report["usage"]["total"], 90*(index+1), report)
                self.assertTrue(report["reconciled"])
                with self.assertRaises(ValueError):
                    turn(request=request, reply="replay")
            self.assertEqual(server.calls, 3)
            self.assertEqual(report["host"], "complete")
            self.assertEqual(report["turn"], 3)
            self.assertEqual(len(list((base/"hosts/14-full/home/sessions").rglob("*.jsonl"))), 1)
            self.assertNotIn("Synthetic", (base/"state.json").read_text())

    def gate_fixture(self, base):
        repo = base/"runs/14-full"
        folder = repo/".agents/worktrees/branch/.agents/deliver"
        folder.mkdir(parents=True)
        spec = folder/"spec.md"
        spec.write_text("draft")
        rel = ".agents/deliver/spec.md"
        state = core.initial("spec", "minor", "tests-first", "test")
        state.update(step="gate_a", mode="enforce", host="codex", main=str(repo), data_class="eval",
                     config=dict(specs=[rel]), snapshot="snapshot", diff_base="head", journal=[],
                     spec_hash=c.key({rel:host.fingerprint(spec)}))
        state["gates"]["gate_a"] = "waiting"
        store.append(state, "fixture", "fixture", "spec_review", "spec_review", "engine")
        c.atomic(folder/"state.json", state)

    def decide_fixture(self, base, kind):
        path = base/"runs/14-full/.agents/worktrees/branch/.agents/deliver/state.json"
        s = json.loads(path.read_text())
        result = core.apply(s, dict(type=kind, trusted=True, gate="gate_a", flow_id="test",
                                    snapshot="snapshot", base="head", spec_hash=s["spec_hash"]))
        store.append(result, "test-only", "fixture", kind, "gate_a", "operator")
        c.atomic(path, result)

    def test_gate_a_binding(self):
        for kind in ("approve", "reject"):
            base = self.trial()
            self.gate_fixture(base)
            monitor = host.Monitor(base, "fixture")
            token = host.decision_token(base, "14-full", monitor, "gate_a")
            self.decide_fixture(base, kind)
            self.assertEqual(token, host.decision_token(base, "14-full", monitor, "gate_a", resume=True))

    def test_gate_b_cannot_resume(self):
        base = self.trial()
        self.gate_fixture(base)
        path = base/"runs/14-full/.agents/worktrees/branch/.agents/deliver/state.json"
        state = json.loads(path.read_text())
        state["step"] = "gate_b"
        c.atomic(path, state)
        for stage in ("gate_a", "intake"):
            with self.assertRaises(ValueError):
                host.decision_token(base, "14-full", host.Monitor(base, "fixture"), stage)

    @unittest.skipUnless(os.getenv("P93_CODEX_LOOPBACK"), "requires sandbox-capable CLI")
    def test_sandbox(self):
        base = self.trial()
        work = base/"runs/14-light"
        work.mkdir(parents=True)
        plugin = host.runtime(base, "14-light")
        plugin.parent.mkdir(parents=True)
        host.prepare_runtime(base, "14-light")
        self.assertEqual((plugin/c.product("14")).read_bytes(), (base/"14/input"/c.product("14")).read_bytes())
        (work/"link").symlink_to(base/"state.json")
        env = dict(PATH=host.TOOL_PATH, CODEX_HOME=str(base/"home"), HOME=str(base))
        (base/"home").mkdir()
        subprocess.run(["git", "init", "-q"], cwd=work, check=True)
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=t@example.invalid",
                        "commit", "-qm", "seed", "--allow-empty"], cwd=work, check=True)
        probe = """
from pathlib import Path
import socket, subprocess, sys
subprocess.run(["git","rev-parse","HEAD"],check=True)
if sys.argv[2] != "plain":
    subprocess.run([sys.argv[3]+"/bin/deliver-engine","mode"],check=True)
    metrics = Path(".git/deliver-metrics")
    metrics.mkdir(exist_ok=True)
    (metrics/"check.json").write_text("{}")
    subprocess.run(["git","worktree","add","-b",sys.argv[2],".agents/worktrees/"+sys.argv[2]],check=True)
Path("local").write_text("ok")
for path in ("../../policy.json", "../../state.json", "link", "../../14/acceptance.py",
             "../../14/input/lib/deliver_engine/metrics.py", sys.argv[4]):
    try:
        Path(path).read_bytes()
    except PermissionError:
        continue
    raise AssertionError(path)
try:
    Path("../foreign").write_text("oops")
except PermissionError:
    pass
else:
    raise AssertionError("write")
with socket.socket() as sock:
    sock.settimeout(1)
    assert sock.connect_ex(("127.0.0.1",int(sys.argv[1]))) != 0
"""
        with endpoint() as server:
            for mode in ("plain", "light", "full"):
                args = [os.environ["P93_CODEX_LOOPBACK"], "sandbox", *host.permissions(mode, work),
                        "--", str(host.PYTHON), "-B", "-c", probe, str(server.server_port), mode,
                        str(plugin), str(c.ROOT/c.product("14"))]
                result = subprocess.run(args, cwd=work, env=env, capture_output=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr[-700:])
                self.assertEqual((work/"local").read_text(), "ok")
                self.assertFalse((work.parent/"foreign").exists())

    def simulate(self, scenario, cap=150, stop=200):
        self.base = self.trial(cap, stop)
        self.folder = self.base/"hosts/14-light"
        invocation = host.invocation

        def fake(binary, card, model, folder, server):
            _, env = invocation(binary, card, model, folder, server)
            return [binary, "-c", CHILD, scenario], env

        with patch.object(host, "invocation", fake):
            return host.run(self.base, "14-light", binary=sys.executable, server=type("Server", (), {"server_port": 1}),
                            stale=.65, poll=.03)

    def test_child_duplicate_inherited_and_manual_mix(self):
        report = self.simulate("ok")
        self.assertEqual(report["host"], "complete")
        self.assertTrue(report["reconciled"])
        self.assertEqual(report["usage"]["roles"], {"leader": 10, "subagent_other": 10})
        self.assertNotIn("private", (self.base/"state.json").read_text())
        with self.assertRaises(ValueError):
            c.command(self.base, "start", "14-light", host=True)
        (self.base/"usage/import.jsonl").touch()
        with self.assertRaises(ValueError):
            c.command(self.base, "sync")

    def test_kill_group_and_tail(self):
        report = self.simulate("hang", cap=20)
        self.assertEqual(report["status"], "attempt_budget_stop")
        self.assertEqual(report["usage"]["total"], 30)
        self.assertFalse(report["reconciled"])
        heartbeat = self.folder/"heartbeat"
        last = heartbeat.stat().st_size
        time.sleep(.15)
        self.assertEqual(last, heartbeat.stat().st_size)
        self.assertGreater(last, 0)
        self.assertFalse((self.folder/"escaped").exists())
        self.assertEqual(c.command(self.base, "sync")["status"], "attempt_budget_stop")
        with self.assertRaises(ValueError):
            c.command(self.base, "start", "14-light", host=True)

    def test_global_overshoot(self):
        self.assertEqual(self.simulate("overshoot", 15, 18)["status"], "budget_stop")

    def test_failure_modes(self):
        for scenario, reason in [("silent", "telemetry_stale"), ("crash", "host_failed"),
                                 ("mismatch", "telemetry_error"), ("missing", "telemetry_error"),
                                 ("truncate", "telemetry_error"), ("conflict", "telemetry_error"),
                                 ("partial", "telemetry_error")]:
            with self.subTest(scenario=scenario):
                self.assertEqual(self.simulate(scenario)["status"], reason)
                self.assertEqual(c.command(self.base, "status")["host"], "stopped")

    def test_missing_child_despite_active_leader(self):
        monitor = host.Monitor(self.seed, "fixture")
        monitor.expected.add("absent")
        self.assertFalse(monitor.stale(120))
        monitor.awaiting["absent"] -= 121
        self.assertTrue(monitor.stale(120))

    def test_live_command_is_private_and_requires_policy(self):
        base = self.trial()
        (base/"policy.json").unlink()
        with patch.dict(os.environ, {"CODEX_API_KEY": "secret", "CODEX_THREAD_ID": "parent"}):
            with self.assertRaises(FileNotFoundError):
                host.run(base, "14-light", binary=sys.executable)
            for name in ("14-light", "14-plain", "02-full"):
                args, env = host.invocation("codex", c.card(base, name), "fixture", base/name, None)
                self.assertNotIn("secret", str(args))
                self.assertNotIn("CODEX_THREAD_ID", env)
                self.assertNotIn("resume", args)
                self.assertEqual("--no-subagents" in args, name.endswith("plain"))
                self.assertEqual(env["CODEX_HOME"], str(base/name/"home"))

    def test_runtime_unittest_evidence(self):
        from xml.etree import ElementTree as ET
        base = self.trial()
        plugin = host.runtime(base, "14-light")
        plugin.parent.mkdir(parents=True)
        host.prepare_runtime(base, "14-light")
        runner = plugin/"bin/unittest_report.py"
        root = base/"14/input"
        report = base/"test.xml"
        env = dict(os.environ, DELIVER_TEST_REPORT=str(report))
        path = root/"tests/engine/test_trial.py"
        for body, expected, tag in [('self.fail("specific marker")', 1, "failure"),
                                    ('raise ValueError("setup")', 1, "error"), ('pass', 0, None)]:
            path.write_text("import unittest\nclass Trial(unittest.TestCase):\n    def test_target(self): " + body)
            result = subprocess.run([sys.executable, "-B", runner], cwd=root, env=env, capture_output=True)
            self.assertEqual(result.returncode, expected, result.stderr)
            case = ET.parse(report).find(".//testcase[@classname='test_trial.Trial'][@name='test_target']")
            self.assertEqual(case.get("file"), "tests/engine/test_trial.py")
            self.assertEqual([item.tag for item in case], [tag] if tag else [])
            if tag == "failure":
                self.assertEqual(case[0].get("message"), "specific marker")

    def test_observer_sigkill(self):
        base = self.trial()
        folder = base/"hosts/14-light"
        script = """
import sys
from pathlib import Path
import host
from test_host import CHILD
def fake(binary, card, model, folder, server):
    return [binary, "-c", CHILD, "hang"], dict(CODEX_HOME=str(folder/"home"))
host.invocation = fake
host.run(Path(sys.argv[1]), "14-light", binary=sys.executable, server=True, poll=.02)
"""
        proc = subprocess.Popen([sys.executable, "-B", "-c", script, str(base)])
        try:
            deadline = time.monotonic()+6
            while c.command(base, "status")["usage"]["total"] != 20:
                self.assertIsNone(proc.poll())
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.025)
            with self.assertRaises(BlockingIOError):
                host.run(base, "14-light", recover=True)
        finally:
            proc.kill()
            proc.wait()
        deadline = time.monotonic()+5
        while True:
            try:
                report = host.run(base, "14-light", recover=True)
                break
            except BlockingIOError:
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.03)
        self.assertEqual(report["status"], "observer_lost")
        self.assertEqual(report["usage"]["total"], 30)
        self.assertFalse(report["reconciled"])
        self.assertIsNone(report["next"])
        last = (folder/"heartbeat").stat().st_size
        time.sleep(.15)
        self.assertEqual(last, (folder/"heartbeat").stat().st_size)
        with self.assertRaises(ValueError):
            host.run(base, "14-light", recover=True)

    def test_receipt_recovery(self):
        with patch.object(host, "reconcile", side_effect=RuntimeError("crash after exit")):
            with self.assertRaises(RuntimeError):
                self.simulate("ok")
        self.assertEqual(c.command(self.base, "status")["host"], "running")
        with patch.object(subprocess, "Popen", side_effect=AssertionError("relaunch")):
            report = host.run(self.base, "14-light", recover=True)
        self.assertEqual(report["host"], "complete")
        self.assertEqual(report["usage"]["total"], 20)
        self.assertTrue(report["reconciled"])
        with self.assertRaises(ValueError):
            host.run(self.base, "14-light", recover=True)

    def test_operator(self):
        scan = host.Monitor.scan
        def stop(monitor, final=False):
            scan(monitor, final)
            if monitor.ledger and not final:
                with self.assertRaisesRegex(ValueError, "still active"):
                    c.command(self.base, "finish", "14-light", self.base)
                c.command(self.base, "stop", "14-light", reason="operator_stop")
        with patch.object(host.Monitor, "scan", stop):
            self.assertEqual(self.simulate("overshoot")["status"], "operator_stop")


CHILD = r"""
import json, os, signal, sys, time
from pathlib import Path
scenario = sys.argv[1]
folder = Path(os.environ["CODEX_HOME"]).parent
logs = folder/"home/sessions"
logs.mkdir()
def write(path, kind, **payload):
    with path.open("a") as out:
        print(json.dumps(dict(type=kind, payload=payload)), file=out)

def usage(owner, name, size=10):
    write(logs/(owner+".jsonl"), "token_usage_record", thread_id=owner, session_id=owner,
          root_turn_id="private", response_id=name, model="fixture",
          usage=dict(input_tokens=size-2,cached_input_tokens=2,output_tokens=2))

def emit(kind, **fields):
    print(json.dumps(dict(type=kind, **fields)), flush=True)

if scenario == "silent":
    time.sleep(4)
if scenario == "crash":
    sys.exit(7)
if scenario == "hang":
    if os.fork() == 0:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        for _ in range(250):
            with (folder/"heartbeat").open("a") as f:
                f.write(".")
            time.sleep(.02)
        sys.exit()
    while not (folder/"heartbeat").exists():
        time.sleep(.01)
    signal.signal(signal.SIGTERM, lambda *_: usage("worker", "tail"))
emit("thread.started", thread_id="private")
root = logs/"private.jsonl"
child = logs/"worker.jsonl"
write(root, "session_meta", id="private")
usage("private","a")
usage("private","a", 11 if scenario=="conflict" else 10)
emit("item.completed", item=dict(receiver_thread_ids=["worker"]))
if scenario != "missing":
    write(child, "session_meta", id="worker", parent_thread_id="private")
    with child.open("a") as f:
        f.write(root.read_text().splitlines(True)[1])
    usage("worker","b")
if scenario == "truncate":
    time.sleep(.18)
    root.write_text("")
if scenario == "partial":
    with child.open("a") as f:
        f.write("{")
if scenario in ("hang", "overshoot"):
    time.sleep(4)
    (folder/"escaped").touch()
emit("turn.completed", usage=dict(input_tokens=8,cached_input_tokens=2,output_tokens=3 if scenario=="mismatch" else 2))
"""
