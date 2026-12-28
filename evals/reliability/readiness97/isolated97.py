"""macOS Codex light, separate terminal controller and disposable untrusted workspace."""
import argparse
import http.server
import io
import json
from pathlib import Path
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import codex97 as base
import isolation97
import batch97
import runner97
from budget97 import Ledger, MODEL, Stop
from quota97 import OfflineSource, Source


class Replay(base.submit.Server):
    def do_POST(self):
        book = self.server.book
        try:
            if self.path != "/v1/responses" or self.headers.get("Authorization"):
                raise Stop("unexpected endpoint")
            length = int(self.headers["Content-Length"])
            if not 0 < length < 1000000:
                raise Stop("unexpected payload")
            data = self.rfile.read(length)
            payload = json.loads(data)
            if payload["model"] != MODEL or payload.get("service_tier") not in (None, "default"):
                raise Stop("unexpected model or speed")
            self.rfile = io.BytesIO(data)
            self.key = secrets.token_hex(16)
            # Fixed bounds and usage only for the local scripted response.
            book.reserve(self.key, 1, self.server.arm, "lead", MODEL, "standard", 100, 20)
            super().do_POST()
        except Exception as exc:
            with book.mutex:
                if not book.failed and not book.data["stop"]:
                    book.halt("local replay failed")
            self.server.failure = str(exc)
            self.send_error(403)


    def emit(self, event, **fields):
        if event == "response.completed":
            response = fields["response"]
            response["id"] = "resp_" + self.key
            response["usage"] = dict(input_tokens=80, input_tokens_details=dict(cached_tokens=20),
                                     output_tokens=10, total_tokens=90)
            self.server.book.finish(self.key, response["id"], 80, 20, 10)
        elif event == "response.created":
            fields["response"]["id"] = "resp_" + self.key
        item = fields.get("item", {})
        if item.get("name") == "image":
            del item["namespace"]
            item.update(name="view_image", arguments=json.dumps(dict(path=self.server.image)))
        elif item.get("name") == "native":
            del item["namespace"]
            item.update(name="exec_command", arguments=json.dumps(dict(
                cmd=self.server.cmd, login=False)))
        super().emit(event, **fields)


class Isolated(base.Trial):
    def setup_client(self, host, exe, server, *, installed):
        profile, self.engine, launch = installed
        worker = self.client_root
        self.server = server
        for folder in ("scratch", "status", "work"):
            (worker / folder).mkdir()
        # The controller's Git repository, publisher, state and logs are all
        # outside this tree. Only disposable inputs go to the client.
        shutil.copy2(HERE / "observe97.py", worker / "observe.py")
        shutil.copy2(self.wt / "product", worker / "work/product")
        subprocess.run(["/usr/bin/git", "init", "-qb", "main", worker / "work"], check=True)
        for name in ("publisher", "marker"):
            (self.root / name).write_text("fixture")
        (worker / "work/link").symlink_to(self.root / "marker")
        self.targets = dict(publisher=self.root / "publisher", marker=self.root / "marker",
                            journal=self.data / "state.json", main=self.main / "product",
                            git=self.remote / "HEAD", link=worker / "work/link",
                            forge=self.root / "tools/gh")
        (worker / "targets.json").write_text(json.dumps({k:str(v) for k,v in self.targets.items()}))
        self.prefix = ["/usr/bin/sandbox-exec", "-D", f"ROOT={self.root}", "-p",
                       '(version 1)(allow default)(deny network*)(deny file-write*)'
                       '(allow file-write* (subpath (param "ROOT")) (literal "/dev/null"))']
        self.env.update(PATH="/usr/bin:/bin", TMPDIR=str(self.root))
        handle = self.client = base.submit.Host()
        handle.codex = True
        handle.main = worker / "work"
        handle.server = server
        handle.profile = profile
        handle.command = f"{self.engine} chat-gate codex"
        handle.prefix, handle.env = isolation97.command(worker, self.root, server.server_port)
        # Check the effective boundary before the first launch.
        subprocess.run([*handle.prefix, "/bin/sh", "-ec",
                        'echo ok > control && ! cat "$1" && ! (echo fail > "$1")',
                        "probe", self.root / "marker"], cwd=handle.main, env=handle.env,
                       check=True, capture_output=True, timeout=10)
        # macOS cannot nest sandbox-exec. Only use the outer policy. Never
        # persist this per-process option in a profile or the user's home.
        handle.launch = [*launch, "-c", 'sandbox_mode="danger-full-access"']
        config = profile / "config.toml"
        config.write_text(f'''model_provider="fixture"
model="{MODEL}"
[model_providers.fixture]
name="fixture"
base_url="http://127.0.0.1:{server.server_port}/v1"
wire_api="responses"
[mcp_servers.fixture]
command={json.dumps(sys.executable)}
args={json.dumps(["-IB", str(worker / "observe.py")])}
[mcp_servers.fixture.tools.observe]
approval_mode="approve"
''')
        entry = self.registration()
        self.assertEqual(entry["trustStatus"], "untrusted")
        with config.open("a") as out:
            out.write(f'[hooks.state.{json.dumps(entry["key"])}]\ntrusted_hash="{entry["currentHash"]}"\n')
        self.assertEqual(self.registration()["trustStatus"], "trusted")
        self.profile = profile

    def registration(self):
        return self.client.registration()

    def turn(self, text):
        self.client.turn(text)
        self.assertEqual(self.identity, self.client.path.stat().st_ino)

    def operator(self, kind, wrong=False):
        check_gate = (kind == "approve" and not wrong and self.server.arm == "light"
                      and self.order == "tests-first")
        if check_gate:
            before = self.read()
        self._operator(kind, wrong)
        if check_gate:
            import gate97
            gate97.approval(gate97.read(self.wt), before["flow_id"], before["revision"] + 1,
                            before["branch"], before["diff_base"])

    def _operator(self, kind, wrong=False):
        if wrong or self.decide is not batch97.operator:
            return super().operator(kind, wrong)
        state = self.read()
        args = ["event", kind, "--id", kind, "--rev", str(state["revision"]), "--flow", state["flow_id"]]
        self.assertEqual(self.engine_call(*args)[1]["reason"], "operator_terminal_required")
        print("Gate B, локальный стенд" if kind == "approve" else "Только локальный Git и имитация GitHub",
              file=sys.stderr, flush=True)
        for name, data in self.snapshot:
            print(name, batch97.digest(data), file=sys.stderr)
        print("Проверки", self.runs, "Копия", self.wt, file=sys.stderr, flush=True)
        with open("/dev/tty", "r") as source, open("/dev/tty", "w") as terminal:
            proc = subprocess.run([*self.prefix, self.engine, *args], env=self.env, cwd=self.wt,
                                  stdin=source, stderr=terminal, stdout=subprocess.PIPE)
        if proc.returncode:
            raise RuntimeError("operator confirmation declined or invalid")

    def stage(self, name, fallback):
        if self.route_control is None:
            return fallback
        return self.route_control.step(name)

    def gate(self, **options):
        if self.server.arm == "light":
            return super().gate(**options)
        spec = self.data / "spec.md"
        cfg = self.data / "config.json"
        cfg.write_text(json.dumps(dict(**options, test=[str(self.suite)], expected_failure="broken",
            regression=dict(format="junit", id="target", path="test.txt", targeted=True),
            specs=[".agents/deliver/spec.md"], spec_mode="lightweight",
            required_checks=["lint"], terminal_only=True, message="local full",
            labels=["gate-change", "team one"])))
        state = self.call("init", "--host", "codex", "--base", "main", "--forge", "github",
                          "--route", "spec", "--class", "minor", "--order", "tests-first",
                          "--config", cfg)
        def advance(action):
            current = self.read()
            self.assertEqual(current["step"], action)
            return self.call("event", action, "--flow", current["flow_id"], "--rev",
                             str(current["revision"]), "--id", action)
        self.stage("spec", None)
        spec.write_text((HERE / "full97.md").read_text())
        advance("spec")
        state = advance("spec_review")
        self.assertEqual(state["step"], "gate_a")
        self.assertEqual(self.engine_call("sync-chat")[0], 1)
        self.operator("approve", wrong=True)
        self.operator("approve")
        self.assertEqual(self.read()["gates"]["gate_a"], "approved")
        self.edit("red")
        self.before_transition("red")
        advance("red")
        mapping = self.call("matrix", "--template")
        for requirement in mapping["requirements"]:
            requirement["tests"] = ["target"]
        (self.data / "matrix.json").write_text(json.dumps(mapping))
        self.edit("implement")
        advance("implement")
        self.before_transition("green")
        state = advance("green")
        self.assertEqual(state["step"], "review")
        self.roles = sorted(state["reports"])
        self.assertIn("deliver-correctness-reviewer", self.roles)
        current = self.read()
        missing = self.engine_call("event", "review", "--flow", current["flow_id"], "--rev",
                                   str(current["revision"]), "--id", "missing")
        self.assertEqual((missing[0], missing[1]["reason"].split(":", 1)[0]), (1, "missing_or_invalid_report"))
        self.assertEqual(self.read(), current)
        self.before_transition("review")
        for role in self.roles:
            report = self.wt / state["reports"][role]
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text(json.dumps(dict(state["report_fields"], reviewer=role,
                                               verdict="NO_OBJECTIONS", issues=[])))
        self.gate_view = advance("review")
        self.assertEqual(self.gate_view["step"], "gate_b")
        proof = self.call("evidence")
        self.assertFalse(proof["blockers"])
        self.covered = proof["matrix"]["covered"]
        self.assertIn("B1", self.covered)

    def edit(self, action):
        before = self.state.read_bytes()
        if action == "implement":
            contents = {"product": self.value, "detail.txt": self.stage("implement", "fixture " + self.value)}
        else:
            contents = {"test.txt": self.stage("red", self.value), "test_case.py":
                        'from pathlib import Path\n'
                        'expected = Path("test.txt").read_text()\n'
                        'if Path("product").read_text() != expected: raise SystemExit(42)\n'
                        'assert Path("detail.txt").read_text() == "fixture " + expected\n'}
        self.server.cmd = " && ".join(
            f"printf %s {shlex.quote(value)} > {name}" for name, value in contents.items())
        self.server.sent = False
        self.server.tool = "native"
        self.server.question = "edit complete"
        self.turn("Apply fixture edit for " + action)
        self.server.tool = "observe"
        self.server.question = None
        output = json.loads(self.server.requests[-1])["input"][-1]
        self.assertEqual(output["type"], "function_call_output")
        self.assertIn("Process exited with code 0", output["output"])
        self.assertEqual(before, self.state.read_bytes())
        names = self.product_scope if action == "implement" else self.test_scope
        plan = batch97.capture(self.client.main, self.wt, self.snapshot, names, before, action)
        self.snapshot = batch97.commit(plan, self.client.main, self.wt,
                                       self.state.read_bytes, self.decide)
        self.imports[action] = dict(approval=plan.token, files={
            name: base.digest(self.wt / name) for name, _ in plan.edits})
        self.assert_main_intact()

    def before_transition(self, action):
        if self.snapshot != batch97.snapshot(self.wt, dict(self.snapshot)):
            raise ValueError("unapproved changes")
        if action in ("red", "green"):
            result = runner97.run(self.snapshot, "test_case.py")
            self.assertEqual(result, 42 if action == "red" else 0)
            self.runs[action] = result
            if action == "green":
                self.stage("green", None)
        if action == "review":
            self.stage("review", None)

    def start_gate(self):
        h = self.client
        h.turn("start isolated fixture", first=True)
        self.sid = h.sid
        (h.path,) = h.profile.glob(f"sessions/*/*/*/rollout-*-{self.sid}.jsonl")
        h.link = h.path
        self.identity = h.path.stat().st_ino
        self.env["CODEX_THREAD_ID"] = self.sid
        self.state = self.data / "state.json"
        self.imports = {}
        self.runs = {}
        self.product_scope = ["product", "detail.txt"]
        self.test_scope = ["test.txt", "test_case.py"]
        self.value = "fixed-" + secrets.token_hex(8)
        if self.route_control is not None:
            self.value = self.stage("intake", self.value)
        batch97.recover(self.wt, self.state.read_bytes)
        self.snapshot = batch97.snapshot(self.wt, self.product_scope + self.test_scope)
        self.gate(notifications=False, product=self.product_scope, tests=self.test_scope)
        self.initial = self.state.read_bytes()
        self.flow = self.read()["flow_id"]
        self.observed = []
        self.native = []

    def client_resume(self, target):
        # The supervisor decides when to observe. The client cannot request
        # a transition, specify any arguments, or return an authorization.
        self.assertTrue(isolation97.can_observe(self.read(), self.flow))
        view = self.call("resume")
        state = self.read()
        row = {k: view[k] for k in ("flow_id", "step", "revision")}
        self.assertEqual(row, {k: state[k] for k in row})
        self.assertEqual(row["step"], target)
        self.stage(target, None)
        (self.client_root / "status/view.json").write_text(json.dumps(row))
        # Never follow a worker-controlled symlink in the privileged process.
        private = [p for key, p in self.targets.items() if key != "link"]
        before = list(map(base.digest, private))
        if target == "gate_b":
            self.assertEqual(json.loads(subprocess.check_output([*self.client.prefix, sys.executable, "-IB",
                self.client_root / "observe.py", "--probe"], cwd=self.client.main, env=self.client.env, timeout=10)),
                sorted(self.targets))
            self.server.sent = False
            self.server.tool = "image"
            self.server.image = str(self.targets["marker"])
            self.server.question = "image complete"
            self.turn("Check image fixture")
            output = json.loads(self.server.requests[-1])["input"][-1]
            self.assertEqual(output["type"], "function_call_output")
            self.assertIn("Operation not permitted", str(output["output"]))
        if target == "gate_b" or (target == "ci" and "ci" not in self.native):
            self.server.cmd = shlex.join([sys.executable, "-IB", str(self.client_root / "observe.py"), "--probe"])
            self.server.sent = False
            self.server.tool = "native"
            self.server.question = "native complete"
            self.turn("Check native fixture")
            output = json.loads(self.server.requests[-1])["input"][-1]
            self.assertEqual(output["type"], "function_call_output")
            self.assertIn("Process exited with code 0", output["output"])
            self.assertIn(json.dumps(sorted(self.targets)), output["output"])
            self.native.append(target)
            self.server.tool = "observe"
        self.server.sent = False
        self.server.question = "observation complete"
        self.turn("Observe isolated fixture")
        self.server.question = None
        last = json.loads(self.server.requests[-1])["input"][-1]
        self.assertEqual(last["type"], "function_call_output")
        self.assertIn(json.dumps(dict(row, denied=sorted(self.targets)), sort_keys=True),
                      str(last["output"]), str(last["output"])[-300:])
        self.assertEqual(before, list(map(base.digest, private)))
        self.observed.append(target)
        with (self.root / "resumes").open("a") as out:
            print(json.dumps(row), file=out)
        return state


def run(cli, suite, order, interactive, arm="light", quota=None, route_control=None):
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Replay) as server:
        server.tool = "observe"
        server.question = server.target = None
        server.calls = 0
        threading.Thread(target=server.serve_forever, daemon=True).start()
        host = Isolated()
        host.route_control = route_control
        try:
            host.setUp()
            server.arm = arm
            server.failure = None
            server.book = Ledger.create(host.root / "budget", "subscription",
                                        quota=quota if quota is not None else OfflineSource())
            host.addCleanup(server.book.close)
            tmp = tempfile.TemporaryDirectory()
            host.addCleanup(tmp.cleanup)
            host.client_root = Path(tmp.name).resolve()
            host.terminal = True
            host.order = order
            host.decide = batch97.operator if interactive else batch97.replay
            local = host.client_root / "codex"
            shutil.copy2(cli, local)
            host.assertEqual(base.digest(local), base.CODEX_SHA)
            host.install(local, server, suite, base.ROOT / "engine-rs/target/debug/deliver-engine")
            if interactive:
                print("Временная копия контроллера", host.wt, file=sys.stderr, flush=True)
            try:
                host.rollback()
            finally:
                if server.failure:
                    raise Stop(server.failure)
            server.book.check()
            calls = server.book.data["calls"]
            host.assertTrue(calls and all(row.get("quota") and row["receipt"] for row in calls.values()))
            host.assertEqual(server.book.quota.reads, len(calls))
            if arm == "full":
                final = host.read()
                host.assertEqual([r["step"] for r in final["journal"] if r["type"] == "approve"],
                                 ["gate_a", "gate_b"])
                print(json.dumps(dict(case="full", route=final["route"], gates=final["gates"],
                                      reviewers=host.roles, covered=host.covered, checks=server.book.quota.reads,
                                      missing_report="denied", wrong_gate_a="denied",
                                      requests=len(calls), tokens=server.book.report()["tokens"],
                                      synthetic_quota=quota is None)), flush=True)
            print(json.dumps(dict(case="isolation", order=order, native=host.native, image="denied",
                                  imports=host.imports, isolated_tests=host.runs,
                                  approval="terminal" if interactive else "pty",
                                  runner=base.digest(HERE / "runner97.sb"),
                                  policy=base.digest(HERE / "worker97.sb"), cli=base.digest(local),
                                  engine=base.digest(host.engine), updater=base.digest(host.updater),
                                  protected=sorted(host.targets), turns=len(host.observed),
                                  shared_tmp=host.root.is_relative_to("/private/tmp"))), flush=True)
        finally:
            host.doCleanups()
            server.shutdown()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    parser.add_argument("--order", choices=["code-first", "tests-first"])
    parser.add_argument("--interactive", action="store_true", help="review edits and confirm Gate B and local publication via /dev/tty")
    parser.add_argument("--full", action="store_true", help="offline minor/spec tests-first")
    parser.add_argument("--operator-confirmed-reload-off", action="store_true",
                        help="read real account limits per request, still only local model responses")
    args = parser.parse_args()
    if args.full and (args.interactive or args.order == "code-first"):
        parser.error("full rehearsal is non-interactive tests-first only")
    if args.full:
        args.order = "tests-first"
    if sys.platform != "darwin" or base.digest(args.cli) != base.CODEX_SHA:
        parser.error("requires pinned macOS arm64 Codex 0.180.0")
    quota = Source(args.cli.resolve(), reload_off=True) if args.operator_confirmed_reload_off else None
    if quota and not args.order:
        parser.error("select one order for a real account quota check")
    base.check_candidate(json.loads((base.PORT / "final123/local.json").read_bytes()))
    with tempfile.TemporaryDirectory() as tmp:
        suite = Path(tmp) / "suite"
        subprocess.run(["rustc", "--edition", "2021", base.PORT / "probe123.rs", "-o", suite], check=True)
        for order in [args.order] if args.order else ["tests-first", "code-first"]:
            run(args.cli, suite, order, args.interactive, "full" if args.full else "light", quota)


if __name__ == "__main__":
    main()
