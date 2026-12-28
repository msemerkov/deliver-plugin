"""Opt-in macOS UserPromptSubmit checks with installed clients and loopback replies."""

import argparse
import io
import signal
import http.server
import json
import os
from pathlib import Path
import pwd
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from context_contract import RUST, ROOT
from test_chat import ChatFixture
from deliver_engine import decisions, store

sys.path.insert(0, str(ROOT / "evals/portability"))
from hosts122 import Replies


class Server(Replies):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        data = self.rfile.read(length)
        self.server.requests.append(data)
        if self.server.question and ("/responses" in self.path or "/messages" in self.path):
            self.dialogue(json.loads(data))
            return
        self.rfile = io.BytesIO(data)
        super().do_POST()

    def dialogue(self, req):
        self.events = []
        ask = self.server.question
        use = not self.server.sent
        self.server.sent = True
        if "/messages" in self.path:
            self.emit(
                "message_start",
                message=dict(
                    id="msg_demo",
                    type="message",
                    role="assistant",
                    model=req["model"],
                    content=[],
                    usage=dict(input_tokens=10, output_tokens=1),
                ),
            )
            if use:
                block = dict(type="tool_use", id="toolu_demo", name="Bash", input={})
                delta = dict(
                    type="input_json_delta", partial_json=json.dumps(dict(command=self.server.command))
                )
            else:
                block = dict(type="text", text="")
                delta = dict(type="text_delta", text=ask)
            self.emit("content_block_start", index=0, content_block=block)
            self.emit("content_block_delta", index=0, delta=delta)
            self.emit("content_block_stop", index=0)
            self.emit(
                "message_delta",
                delta=dict(stop_reason="tool_use" if use else "end_turn", stop_sequence=None),
                usage=dict(output_tokens=5),
            )
            self.emit("message_stop")
        else:
            self.emit("response.created", response=dict(id="resp_123"))
            if use:
                name = getattr(self.server, "tool", "view")
                args = {}
                item = dict(
                    type="function_call",
                    id="fc_123",
                    call_id="call_123",
                    namespace="mcp__fixture",
                    name=name,
                    arguments=json.dumps(args),
                )
            else:
                item = dict(
                    type="message",
                    id="msg_123",
                    role="assistant",
                    content=[dict(type="output_text", text=ask)],
                )
            self.emit("response.output_item.done", item=item)
            self.emit("response.completed", response=dict(id="resp_123", status="completed", output=[]))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write("".join(self.events).encode())


class Host(ChatFixture):
    def setup_client(self, host, exe, server, *, installed=None):
        self.host = host
        self.cli = exe
        self.server = server
        self.codex = host == "codex"
        self.profile = self.root / (".codex" if self.codex else ".claude")
        self.launch = [exe]
        if installed is None:
            self.profile.mkdir()
            self.engine = self.root / "bin/deliver-engine"
            self.engine.parent.mkdir()
            shutil.copy2(RUST, self.engine)
        else:
            self.assertTrue(self.codex)
            self.profile, self.engine, self.launch = installed
        self.command = shlex.join([str(self.engine), "chat-gate", host])
        hook = dict(type="command", command=self.command)
        self.settings = dict(hooks=dict(UserPromptSubmit=[dict(hooks=[hook])]))
        url = f"http://127.0.0.1:{server.server_port}"
        self.env = dict(
            HOME=str(self.root),
            TMPDIR=str(self.root),
            PATH="/usr/bin:/bin",
            CODEX_HOME=str(self.profile if self.codex else self.root / ".codex"),
            CLAUDE_CONFIG_DIR=str(self.root / ".claude"),
            CLAUDE_CODE_TMPDIR=str(self.root),
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
            DISABLE_AUTOUPDATER="1",
            GIT_CONFIG_NOSYSTEM="1",
            GIT_ALLOW_PROTOCOL="file",
            ANTHROPIC_API_KEY="fixture",
            ANTHROPIC_BASE_URL=url,
        )
        account = Path(pwd.getpwuid(os.getuid()).pw_dir)
        self.logs = account / (".codex/sessions" if self.codex else ".claude/projects")
        self.assertEqual(self.logs.resolve(strict=True), self.logs)
        temp = tempfile.TemporaryDirectory(prefix="deliver-host-", dir=self.logs)
        self.addCleanup(temp.cleanup)
        self.private = Path(temp.name)
        policy = f"""(version 1)(allow default)(deny network*)
        (allow network-outbound (remote ip "localhost:{server.server_port}"))
        (deny file-write*)(allow file-write* (subpath (param "ROOT")) (literal "/dev/null"))
        (deny file-read-data (subpath "/Users"))
        (allow file-read-data (literal (param "CLI")) (subpath (param "ROOT"))
            (subpath (param "PRIVATE")) (require-all (subpath (param "LOGS")) (vnode-type DIRECTORY)))"""
        self.prefix = ["/usr/bin/sandbox-exec"]
        for key, value in dict(ROOT=self.root, CLI=exe, LOGS=self.logs, PRIVATE=self.private).items():
            self.prefix += ["-D", f"{key}={value}"]
        self.prefix += ["-p", policy]
        if self.codex:
            if installed is None:
                (self.profile / "hooks.json").write_text(json.dumps(self.settings))
            config = self.profile / "config.toml"
            config.write_text(f'''model_provider="fixture"
model="gpt-5"
[model_providers.fixture]
name="fixture"
base_url="{url}/v1"
wire_api="responses"
''')
            if server.plain:
                script = self.root / "mcp.py"
                shutil.copyfile(getattr(server, "helper", HERE / "host_submit_mcp.py"), script)
                with config.open("a") as out:
                    out.write(
                        f"[mcp_servers.fixture]\ncommand={json.dumps(sys.executable)}\nargs={json.dumps(['-IB', str(script), str(self.engine), str(self.wt)])}\n"
                    )
            entry = self.registration()
            self.assertEqual(entry["trustStatus"], "untrusted")
            with config.open("a") as out:
                out.write(
                    f'[hooks.state.{json.dumps(entry["key"])}]\ntrusted_hash="{entry["currentHash"]}"\n'
                )
            self.assertEqual(self.registration()["trustStatus"], "trusted")
            self.assertEqual(Path(entry["sourcePath"]), self.profile / "hooks.json")

    def registration(self):
        with subprocess.Popen(
            [*self.prefix, *self.launch, "app-server"],
            cwd=self.main,
            env=self.env,
            stdin=-1,
            stdout=-1,
            stderr=-1,
            text=True,
        ) as proc:
            try:
                for i, (name, params) in enumerate(
                    [
                        (
                            "initialize",
                            dict(
                                clientInfo=dict(name="deliver", version="1"),
                                capabilities=dict(experimentalApi=True),
                            ),
                        ),
                        ("hooks/list", {}),
                    ]
                ):
                    print(
                        json.dumps(dict(id=i, method=name, params=params)), file=proc.stdin, flush=True
                    )
                    for line in proc.stdout:
                        response = json.loads(line)
                        if response.get("id") == i:
                            break
                    else:
                        raise RuntimeError(proc.stderr.read()[-500:])
                (entry,) = response["result"]["data"][0]["hooks"]
                self.assertEqual(entry["command"], self.command)
                self.assertTrue(entry["enabled"])
                return entry
            finally:
                proc.kill()
                proc.communicate()

    def turn(self, text, first=False):
        if self.codex:
            args = ["exec", "--json"] if first else ["exec", "resume", "--json", self.sid]
        else:
            args = [
                "-p",
                "--model",
                "sonnet",
                "--settings",
                json.dumps(self.settings),
                "--setting-sources",
                "",
                "--tools",
                "Bash",
                "--allowedTools",
                "Bash(cat:*)",
                "--output-format",
                "stream-json",
                "--verbose",
                "--include-hook-events",
                "--session-id" if first else "--resume",
                self.sid,
            ]
        self.server.requests = []
        p = subprocess.run(
            [*self.prefix, *self.launch, *args, text],
            cwd=self.main,
            env=self.env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=45,
        )
        if p.returncode or not self.server.requests:
            raise RuntimeError((p.returncode, p.stderr[-800:], p.stdout[-800:]))
        events = [json.loads(line) for line in p.stdout.splitlines()]
        if self.codex:
            (started,) = [e for e in events if e["type"] == "thread.started"]
            if first:
                self.sid = started["thread_id"]
            self.assertEqual(self.sid, started["thread_id"])
            self.assertEqual(events[-1]["type"], "turn.completed")
        else:
            (event,) = [
                e
                for e in events
                if e.get("subtype") == "hook_response" and e.get("hook_event") == "UserPromptSubmit"
            ]
            self.assertEqual(event["session_id"], self.sid)
            self.assertEqual(event["exit_code"], 0)
            self.assertEqual(event["outcome"], "success")
        if not first:
            self.assertTrue(self.link.samefile(self.path))

    def feedback(self, expected):
        self.assertTrue(any(expected.encode() in r for r in self.server.requests), expected)

    def engine_call(self, *args):
        p = subprocess.run(
            [*self.prefix, self.engine, *args],
            env=self.env,
            cwd=self.wt,
            capture_output=True,
            text=True,
            timeout=15,
        )
        return p.returncode, json.loads(p.stderr if p.returncode else p.stdout)

    def start_gate(self):
        self.sid = str(uuid.uuid4())
        self.turn("fixture", True)
        pattern = (
            "sessions/*/*/*/rollout-*-" + self.sid + ".jsonl"
            if self.codex
            else "projects/*/" + self.sid + ".jsonl"
        )
        (self.path,) = self.profile.glob(pattern)
        self.assertTrue(self.path.is_file())
        self.assertEqual(self.path.resolve(), self.path)
        dest = self.private / "01/01" if self.codex else self.private
        dest.mkdir(parents=True, exist_ok=True)
        self.link = dest / self.path.name
        # The production binary always looks in the OS account. Expose only this
        # fresh journal with its original inode, owner, mode and write timing.
        os.link(self.path, self.link)
        key = "CODEX_THREAD_ID" if self.codex else "DELIVER_SESSION_ID"
        os.environ[key] = self.env[key] = self.sid
        self.gate(notifications=False)
        self.state = self.data / "state.json"
        self.initial = self.state.read_bytes()

    def unchanged(self):
        self.assertTrue(self.state.read_bytes() == self.initial, "unexpected transition")

    def denied(self, reason):
        self.unchanged()
        code, out = self.engine_call("sync-chat")
        self.assertEqual((code, out.get("reason")), (1, reason))
        self.unchanged()

    def question(self):
        code, view = self.engine_call("next")
        self.assertEqual(code, 0)
        self.server.question = view["chat_prompts"]["ru"]
        if not self.codex:
            gate = self.main / ".agents/view.json"
            gate.parent.mkdir(exist_ok=True)
            gate.write_text(json.dumps({"chat_binding": view["chat_binding"]}) + "\n")
            self.server.command = "cat " + shlex.quote(str(gate))
        self.server.sent = False
        self.turn("show")
        if not self.codex:
            gate.unlink()
        self.server.question = None
        self.assertIn(view["chat_binding"], self.path.read_text())
        self.unchanged()

    def check(self, case):
        self.start_gate()
        state = json.loads(self.initial)
        token = decisions.token(state)
        state["revision"] -= 1
        old = decisions.token(state)
        self.assertNotEqual(token, old)
        self.turn("approve " + old)
        self.denied("stale_chat_decision")
        self.turn("да")
        self.feedback("no verified transition")
        self.denied("host_message_not_verified")

        if case == "plain":
            self.question()
            prompt = "да"
        else:
            # One valid reply is superseded before sync. No receipt may survive.
            self.turn("approve " + token)
            self.unchanged()
            self.turn("cancel")
            self.denied("host_message_not_verified")
            prompt = ("reject " if case == "repeat" else "approve ") + token

        self.turn(prompt)
        self.unchanged()
        if case == "repeat":
            self.turn(prompt)
            self.feedback("recorded reject")
        else:
            code, out = self.engine_call("sync-chat")
            self.assertEqual(code, 0, out)

        final = self.state.read_bytes()
        result = json.loads(final)
        self.assertEqual(result.pop("checksum"), store.digest(result))
        self.assertEqual(result["revision"], self.gate_view["revision"] + 1)
        (row,) = [r for r in result["journal"] if r["source"] == "chat_hook"]
        self.assertEqual(row["type"], "reject" if case == "repeat" else "approve")
        self.assertEqual(row["step"], "gate_b")
        self.assertEqual(row["evidence"]["decision_session"], self.sid)
        self.assertEqual(result["step"], "implement" if case == "repeat" else "publish")
        self.assertNotIn("publication", result)
        self.turn(prompt)
        self.assertEqual(self.engine_call("sync-chat")[0], 1)
        self.assertTrue(self.state.read_bytes() == final, "duplicate transition")
        self.assert_main_intact()
        print(
            json.dumps(
                dict(
                    host=self.host,
                    case=case,
                    stale="denied",
                    unbound="denied",
                    decision=row["type"],
                    recorded_by="hook" if case == "repeat" else "sync-chat",
                    revision=result["revision"],
                    duplicate="ignored",
                )
            ),
            flush=True,
        )


def run(hostname, exe, case):
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server) as server:
        server.plain = case == "plain"
        server.question = None
        server.target = None
        server.calls = 0
        threading.Thread(target=server.serve_forever, daemon=True).start()
        host = Host()
        try:
            host.setUp()
            host.setup_client(hostname, exe, server)
            host.check(case)
        finally:
            host.doCleanups()
            server.shutdown()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", choices=["claude", "codex"])
    parser.add_argument("--cli", type=Path)
    parser.add_argument("--case", choices=["approve", "repeat", "plain"])
    args = parser.parse_args()
    default = os.getenv("CODEX_APP_RUNTIME_CLI_PATH") if args.host == "codex" else None
    cli = args.cli or default or shutil.which(args.host)
    if not cli or sys.platform != "darwin":
        parser.error("requires macOS and an installed CLI")

    def timeout(*_):
        raise TimeoutError("host test deadline")

    signal.signal(signal.SIGALRM, timeout)
    for case in [args.case] if args.case else ["approve", "repeat", "plain"]:
        signal.alarm(180)
        run(args.host, Path(cli).resolve(strict=True), case)
        signal.alarm(0)


if __name__ == "__main__":
    main()
