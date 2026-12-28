"""Signed installation, offline checks and opt-in real Claude Code on loopback."""
import ctypes
import errno
import hashlib
import http.server
import platform
import json
import os
import socket
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_update123 as update
from check_admission122 import respond
from stop122 import Dialogue

REAL = "--real" in sys.argv
LANDLOCK_CREATE_RULESET = 444  # Linux x86_64 and aarch64
if REAL:
    sys.argv.remove("--real")


def deny_landlock():
    """Inject EPERM on landlock_create_ruleset in this test child only."""
    class Insn(ctypes.Structure):
        _fields_ = [("code", ctypes.c_ushort), ("jt", ctypes.c_ubyte),
                    ("jf", ctypes.c_ubyte), ("k", ctypes.c_uint)]

    class Program(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ushort), ("filter", ctypes.POINTER(Insn))]

    code = (Insn * 4)(Insn(0x20, 0, 0, 0), Insn(0x15, 0, 1, LANDLOCK_CREATE_RULESET),
                      Insn(6, 0, 0, 0x50001), Insn(6, 0, 0, 0x7fff0000))
    prctl = ctypes.CDLL(None).prctl
    if prctl(38, 1, 0, 0, 0) or prctl(22, 2, ctypes.byref(Program(4, code))):
        raise RuntimeError("test filter unavailable")


class SessionDialogue(Dialogue):
    def do_POST(self):
        plan = max(self.server.job.glob("*/assignment.json"), key=lambda f: f.stat().st_mtime_ns)
        if plan != getattr(self.server, "plan", None):
            self.server.requests = []
            self.server.plan = plan
        super().do_POST()


class Installed(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name).resolve()
        key, media = cls.root / "key", cls.root / "media"
        store = cls.root / "operator's plugin"
        cls.addClassCleanup(update.writable, store)
        update.keypair(key)
        update.seal(update.pack(update.CURRENT, 1), key, media)
        subprocess.check_call([update.UPDATER, "init", store, key.with_suffix(".der")])
        cls.plugin = Path(subprocess.check_output(
            [update.UPDATER, "install", store, media], text=True).strip()) / "plugin"
        cls.engine = cls.plugin / "bin/deliver-engine"
        cls.export = cls.root / "export"
        cls.export.mkdir()
        (cls.export / "brief.md").write_text("review")
        (cls.export / "file").write_text("candidate")

    def test_instructions(self):
        guide = (self.plugin / "docs/admission.md").read_text()
        self.assertIn('"$D" admit-claude', guide)
        self.assertIn("Landlock ABI 6", guide)
        for stage in ("spec", "combined", "major"):
            self.assertIn(f"`{stage}`", guide)
        self.assertNotIn("Validate reports via `SubagentStop` or", guide)
        self.assertIn("admit-claude", (self.plugin / "skills/deliver/SKILL.md").read_text())

        for name in ("code", "correctness", "spec"):
            agent = (self.plugin / f"agents/deliver-{name}-reviewer.md").read_text()
            self.assertIn("report_path: .agents/deliver/reports/assigned.json", agent)

    def test_missing_brief(self):
        empty = self.root / "no-brief"
        empty.mkdir()
        (empty / "file").write_text("candidate")
        self.export = empty
        self.attempt("brief", "spec", "/usr/bin/true", 1, "missing review brief")

    def test_registered_hook(self):
        hooks = json.loads((self.plugin / "hooks/hooks.json").read_bytes())["hooks"]
        command = shlex.split(hooks["SubagentStop"][0]["hooks"][0]["command"])
        self.assertEqual(command[0], str(self.engine))
        event = dict(agent_type="deliver:deliver-spec-reviewer", session_id="session",
                     agent_id="reviewer", hook_event_name="SubagentStop",
                     cwd=str(self.root), stop_hook_active=False,
                     last_assistant_message="report_path: .agents/deliver/reports/assigned.json")
        p = subprocess.run(command, cwd=self.root, env={"DELIVER_CLAUDE_ADMISSION": "1"},
                           input=json.dumps(event), text=True, capture_output=True)
        self.assertEqual(p.returncode, 2, p)
        self.assertIsNone(json.loads(p.stderr)["digest"])

    def test_no_events(self):
        expected = "missing Claude"
        self.attempt("noevents", "combined", "/missing/claude", 1, expected)
        self.attempt("noevents", "combined", "/missing/claude", 1, "spent or unavailable job")

    @unittest.skipUnless(sys.platform == "linux" and os.getenv("CLAUDE_PROBE"),
                         "use claude123-linux.sh for Linux isolation")
    def test_isolation(self):
        self.export = self.root / "probe-input"
        shutil.copytree(type(self).export, self.export)
        with socket.socket() as relay, socket.socket() as other:
            for listener in (relay, other):
                listener.bind(("127.0.0.1", 0))
                listener.listen()
            (self.export / "port").write_text(str(other.getsockname()[1]))
            self.attempt("isolation", "spec", os.environ["CLAUDE_PROBE"],
                         relay.getsockname()[1], "incomplete CLI")
            task = self.root / "isolation/deliver-spec-reviewer"
            self.assertFalse((task / "profile/link").exists())
            print("blocked hard link:", (task / "profile/link-error").read_text(), flush=True)
            self.assertEqual((task / "profile/probe").read_bytes(), b"ok")
            self.assertEqual((task / "repo/.agents/deliver/reports/probe").read_bytes(), b"ok")

    @unittest.skipUnless(sys.platform == "linux", "Linux namespace and Landlock")
    def test_isolation_unavailable(self):
        with socket.socket() as relay:
            relay.bind(("127.0.0.1", 0))
            relay.listen()
            if set(os.listdir("/sys/class/net")) == {"lo"}:
                # Some emulators implement neither Landlock nor seccomp filters.
                # Require the engine itself to fail closed on the missing syscall.
                libc = ctypes.CDLL(None, use_errno=True)
                abi = libc.syscall(LANDLOCK_CREATE_RULESET, 0, 0, 1)
                missing = abi == -1 and ctypes.get_errno() == errno.ENOSYS
                reason = ("Function not implemented (os error 38)" if missing else
                          "Operation not permitted (os error 1)")
                self.attempt("blocked", "spec", "/usr/bin/true", relay.getsockname()[1],
                             "Claude isolation unavailable: " + reason,
                             preexec_fn=None if missing else deny_landlock)
            else:
                self.attempt("routed", "spec", "/usr/bin/true", relay.getsockname()[1],
                             "Claude isolation unavailable: loopback-only network required")

    def attempt(self, case, stage, cli, port, expected, preexec_fn=None):
        job = self.root / case
        marker = self.root / (case + ".next")
        p = subprocess.run([self.engine, "admit-claude", job, self.export, "1",
                            stage, cli, str(port), "--", "/bin/sh", "-ec",
                            'cat > "$1"', "_", marker],
                           capture_output=True, timeout=145, preexec_fn=preexec_fn)
        self.assertEqual(p.returncode, int(expected != "accepted"), p)
        result = json.loads(p.stdout if p.returncode == 0 else p.stderr)
        if case == "isolation":
            failure = job / "deliver-spec-reviewer/profile/failure"
            if failure.exists():
                self.fail(failure.read_text())
        self.assertEqual(result.get("reason", "accepted"), expected, result)
        self.assertIs(result["accepted"], expected == "accepted")
        self.assertEqual(result["accepted"], marker.exists())
        if marker.exists():
            bundle = json.loads(marker.read_bytes())
            self.assertEqual(bundle["files"], {"file": "Y2FuZGlkYXRl", "brief.md": "cmV2aWV3"})
            self.assertEqual(set(bundle["reports"]), {
                "spec": {"deliver-spec-reviewer"},
                "combined": {"deliver-correctness-reviewer"},
                "major": {"deliver-code-reviewer", "deliver-correctness-reviewer"},
            }[stage])

    def test_bad_plan(self):
        self.attempt("role", "deliver-code-reviewer", "/usr/bin/true", 1, "bad plan")
        self.attempt("port", "major", "/usr/bin/true", 0, "bad plan")
        self.attempt("relative", "spec", "claude", 1, "bad plan")

    @unittest.skipUnless(REAL, "use --real for Claude Code")
    def test_first_reviewer_objects(self):
        cli = Path(shutil.which("claude")).resolve()
        name = "first-objects"
        job = self.root / name
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), SessionDialogue) as server:
            server.job = job

            def script(agent, child, messages):
                task = SimpleNamespace(**json.loads(server.plan.read_bytes()))
                task.file = Path(task.file)
                case = "objections" if task.fields["reviewer"] == "deliver-code-reviewer" else "valid"
                return respond(task, case, agent, child, messages)

            server.respond = script
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                self.attempt(name, "major", cli, server.server_port, "objections")
            finally:
                server.shutdown()
        for role, verdict in (("code", "OBJECTIONS"), ("correctness", "NO_OBJECTIONS")):
            path = job / f"deliver-{role}-reviewer.json"
            self.assertEqual(json.loads(path.read_bytes())["verdict"], verdict)
        self.assertFalse((job / "bundle.json").exists())

    @unittest.skipUnless(REAL, "use --real for Claude Code")
    def test_real(self):
        cli = Path(shutil.which("claude")).resolve()
        version = subprocess.check_output([cli, "--version"], text=True).strip()
        print(version, flush=True)

        def digest(path):
            with path.open("rb") as f:
                return hashlib.file_digest(f, "sha256").hexdigest()

        self.assertEqual(digest(self.engine), digest(update.CURRENT))
        results = {}
        evidence = dict(host=platform.system(), arch=platform.machine(), version=version,
                        engine=digest(self.engine), updater=digest(update.UPDATER),
                        cli=digest(cli), cases=results)
        self.attempt("silent", "combined", "/usr/bin/true", 1, "incomplete CLI")
        for case, stage, expected in [
            ("valid", "spec", "accepted"), ("malformed", "combined", "hook refused"),
            ("schema", "combined", "hook refused"), ("missing-file", "spec", "hook refused"), ("corrected", "combined", "accepted"),
            ("stale", "combined", "stale report"), ("objections", "combined", "objections"),
            ("two-roles", "major", "accepted"), ("second-invalid", "major", "hook refused"),
        ]:
            with self.subTest(case=case), http.server.ThreadingHTTPServer(("127.0.0.1", 0), SessionDialogue) as server:
                job = self.root / case
                server.job = job
                def script(agent, child, messages):
                    path = server.plan
                    task = SimpleNamespace(**json.loads(path.read_bytes()))
                    task.file = Path(task.file)
                    fault = case
                    if case == "second-invalid" and task.fields["reviewer"] == "deliver-correctness-reviewer":
                        fault = "malformed"
                    block, delta = respond(task, fault, agent, child, messages)
                    if block.get("name") == "Write" and case in ("objections", "schema"):
                        data = json.loads(delta["partial_json"])
                        report = json.loads(data["content"])
                        if case == "objections":
                            report["issues"][0]["confidence"] = "CONFIRMED"
                        else:
                            report["verdict"] = "OBJECTIONS"
                        data["content"] = json.dumps(report)
                        delta["partial_json"] = json.dumps(data)
                    return block, delta
                server.respond = script
                threading.Thread(target=server.serve_forever, daemon=True).start()
                try:
                    self.attempt(case, stage, cli, server.server_port, expected)
                finally:
                    server.shutdown()
                traces = [json.loads(p.read_bytes()) for p in sorted(job.glob("*/events.json"))]
                codes = [t["codes"] for t in traces]
                print(case, expected, codes, flush=True)
                seq = [2, 0] if case in ("malformed", "schema", "missing-file", "corrected", "second-invalid") else [0]
                self.assertEqual(codes, [[0], seq] if stage == "major" else [seq])
                self.assertTrue(all(t["completed"] for t in traces))
                results[case] = dict(stage=stage, decision=expected, hooks=codes,
                                     launched=(self.root / (case + ".next")).exists())
        self.assertEqual(len(results), 9)
        print("CLAUDE123 " + json.dumps(evidence, sort_keys=True), flush=True)


if __name__ == "__main__":
    unittest.main()
