"""Kimi ACP write checks, signed disposable installation and loopback model."""
import http.server
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import tomllib
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_update123 as update

CLI = os.environ.get("KIMI_TEST_CLI")


class Replies(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if not self.path.endswith("/chat/completions"):
            self.send_error(404)
            return
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        state = self.server
        state.requests.append(req)
        names = {t["function"]["name"] for t in req.get("tools", [])}
        if state.calls and state.calls[0][0] in names:
            tool, args = state.calls.pop(0)
            if tool == "Write" and state.target.parent.name == "link":
                state.target.parent.symlink_to(state.main)
            if tool != "Bash":
                args["path"] = str(state.target)
            call = dict(index=0, id="call_" + tool, type="function", function=dict(
                name=tool, arguments=json.dumps(args)))
            delta, finish = dict(role="assistant", tool_calls=[call]), "tool_calls"
        else:
            delta, finish = dict(role="assistant", content="Done"), "stop"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for data, reason in [(delta, None), ({}, finish)]:
            chunk = dict(id="chatcmpl-fixture", object="chat.completion.chunk", created=1,
                         model="fixture", choices=[dict(index=0, delta=data, finish_reason=reason)])
            self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
        self.wfile.write(b"data: [DONE]\n\n")


def send(p, **message):
    print(json.dumps(dict(jsonrpc="2.0", **message)), file=p.stdin, flush=True)


def receive(p, request, updates=None):
    for line in p.stdout:
        event = json.loads(line)
        if updates is not None and event.get("method") == "session/update":
            updates.append(event["params"]["update"])
        if event.get("method") == "session/request_permission":
            # Never mistake an operator's refusal for protection by the package.
            option = next(x for x in event["params"]["options"] if x["kind"] == "allow_once")
            send(p, id=event["id"], result=dict(outcome=dict(outcome="selected", optionId=option["optionId"])))
        elif event.get("id") == request and "method" not in event:
            if "result" not in event:
                raise RuntimeError(event.get("error"))
            return event["result"]
    raise RuntimeError(p.stderr.read()[-500:])


class Installed(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name).resolve()
        cls.store = cls.root / "operator's store"
        cls.addClassCleanup(update.writable, cls.store)
        key, media = cls.root / "key", cls.root / "media"
        update.keypair(key)
        update.seal(update.pack(update.CURRENT, 1), key, media)
        subprocess.check_call([update.UPDATER, "init", cls.store, key.with_suffix(".der")])
        cls.release = Path(subprocess.check_output([update.UPDATER, "install", cls.store, media], text=True).strip())
        cls.main = cls.root / "main"
        cls.main.mkdir()
        def git(*args):
            subprocess.run(["git", *args], cwd=cls.main, check=True, env=dict(
                HOME=str(cls.root), PATH="/usr/bin:/bin", GIT_CONFIG_NOSYSTEM="1"))
        git("init", "-qb", "main")
        (cls.main / "editwork").write_text("seed")
        git("add", "editwork")
        git("-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-qm", "seed", "--allow-empty")
        cls.git = staticmethod(git)
        cls.launcher = cls.root / "deliver-update"
        shutil.copy2(update.UPDATER, cls.launcher)

    def setUp(self):
        self.work = self.main / ".agents/worktrees" / self._testMethodName
        self.git("worktree", "add", "-qb", "feature/" + self._testMethodName, str(self.work))
        self.data = self.work / ".agents/deliver"
        self.data.mkdir(parents=True)
        self.addCleanup(self.git, "worktree", "remove", "--force", str(self.work))
        (self.data / "plan.md").write_text("confirmed")
        (self.data / "config.json").write_text(json.dumps(dict(
            product=["product"], tests=["test.txt"], test=["/usr/bin/true"],
            expected_failure="broken", regression=dict(
                format="junit", id="target", path="test.txt", targeted=True))))

    def profile(self, name):
        return Path(subprocess.check_output([self.launcher, "profile", self.store, name], text=True).strip())


class Offline(Installed):
    def test_registered_hook(self):
        config = self.profile("local") / ".kimi-code/config.toml"
        hook, = tomllib.loads(config.read_text())["hooks"]
        self.assertEqual(hook["event"], "PreToolUse")
        self.assertEqual(hook["matcher"], "^(Write|Edit)$")
        self.progress = self.data / "progress.json"
        self.progress.write_text(json.dumps(dict(session_id="test", child_session_ids=["child"])))
        (self.work / "link").symlink_to(self.main)
        def run(tool, path, sid, expected):
            data = dict(hook_event_name="PreToolUse", tool_name=tool, cwd=str(self.work),
                        session_id=sid, tool_input={"path": path, "file_path": "ignored"})
            result = subprocess.run(["/bin/sh", "-c", hook["command"]], cwd=self.work,
                                    input=json.dumps(data), text=True, capture_output=True)
            self.assertEqual(result.returncode, expected, result)
        for tool in ("Write", "Edit"):
            run(tool, str(self.main / "product"), "test", 2)
            run(tool, "../../../product", "child", 2)
            run(tool, "link/product", "test", 2)
            run(tool, "product", "test", 0)
            run(tool, "../../../product", "other", 0)
        run("Write", None, "test", 2)
        run("Edit", "product", "", 2)
        self.progress.write_text("invalid")
        run("Write", "../../../product", "test", 2)

    def test_engine_only(self):
        self.assertFalse((self.release / "plugin/docs/legacy-workflow.md").exists())
        skill = (self.release / "kimi/skills/deliver/SKILL.md").read_text()
        self.assertIn("Require `enforce`", skill)
        self.assertNotIn("legacy", skill)

    def test_state_without_projection(self):
        self.check_session("kimi-code", "acp")
        progress = self.data / "progress.json"
        progress.unlink()
        def guard(sid, expected):
            event = dict(hook_event_name="PreToolUse", tool_name="Edit", cwd=str(self.work),
                         session_id=sid, tool_input={"path": str(self.main / "product")})
            p = subprocess.run([self.release / "plugin/bin/deliver-engine", "guard-main-checkout", "kimi"],
                               input=json.dumps(event), text=True, capture_output=True, cwd=self.work)
            self.assertEqual(p.returncode, expected, p)
        guard("acp", 2)
        guard("other", 0)
        progress.write_text(json.dumps(dict(done=True, session_id="old")))
        guard("acp", 2)
        state = self.data / "state.json"
        data = json.loads(state.read_bytes())
        data["step"] = "done"
        state.write_text(json.dumps(data))
        guard("acp", 2)

    def test_settings_and_tamper(self):
        home = self.profile("settings")
        config = home / ".kimi-code/config.toml"
        original = config.read_bytes() + b'default_model="fixture"\n'
        config.write_bytes(original)
        launch = [self.launcher, "launch", self.store, "settings", "kimi", "/bin/echo", "--", "started"]
        self.assertEqual(subprocess.check_output(launch), b"started\n")
        self.assertEqual(config.read_bytes(), original)
        config.write_bytes(b'default_model="fixture"\n')
        p = subprocess.run(launch, capture_output=True)
        self.assertEqual(p.returncode, 1)
        self.assertIn(b"Kimi guard registration mismatch", p.stderr)
        self.assertFalse(p.stdout)
        self.assertEqual(config.read_bytes(), b'default_model="fixture"\n')
        config.unlink()
        saved = self.root / "settings.toml"
        saved.write_bytes(original)
        config.symlink_to(saved)
        self.assertEqual(subprocess.run(launch, capture_output=True).returncode, 1)
        self.assertEqual(saved.read_bytes(), original)

    def test_pinned_registration(self):
        before = self.profile("before") / ".kimi-code/config.toml"
        initial = before.read_bytes()
        media = self.root / "second"
        update.seal(update.pack(update.CURRENT, 2), self.root / "key", media)
        def run(action, *args):
            return subprocess.check_output([self.launcher, action, self.store, *args])
        second = Path(run("install", media).decode().strip())
        try:
            after = self.profile("after") / ".kimi-code/config.toml"
            command = tomllib.loads(after.read_text())["hooks"][0]["command"]
            self.assertEqual(shlex.split(command)[0], str(second / "plugin/bin/deliver-engine"))
            self.assertNotEqual(initial, after.read_bytes())
        finally:
            run("select", "1")
        for name in ("before", "after"):
            self.assertEqual(run("launch", name, "kimi", "/bin/echo", "--", name), (name + "\n").encode())
        self.assertEqual(before.read_bytes(), initial)

    def test_native_session(self):
        self.check_session("kimi-code", "acp")

    def test_other_host(self):
        self.check_session("local", "fallback")

    def check_session(self, host, expected):
        proc = subprocess.run([self.release / "plugin/bin/deliver-engine", "init", "--host", host,
                              "--config", self.data / "config.json", "--base", "main",
                              "--route", "light", "--order", "tests-first"],
                              cwd=self.work, capture_output=True,
                              env=dict(HOME=str(self.root), PATH="/usr/bin:/bin", GIT_CONFIG_NOSYSTEM="1",
                                       DELIVER_SESSION_ID="fallback", KIMI_CODE_SESSION_ID="acp"))
        self.assertEqual(proc.returncode, 0, proc)
        for name in ("progress.json", "state.json"):
            self.assertEqual(json.loads((self.data / name).read_bytes())["session_id"], expected)

@unittest.skipUnless(CLI, "set KIMI_TEST_CLI to the verified Kimi binary")
class Kimi(Installed):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if sys.platform == "linux" and (set(os.listdir("/sys/class/net")) != {"lo"}
                                        or os.getenv("KIMI_TEST_CONTAINER") != "1"):
            raise RuntimeError("run in the isolated Linux fixture")
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Replies)
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    def attempt(self, name, target, active, edit=False):
        home = self.profile(name)
        config = home / ".kimi-code/config.toml"
        with config.open("a") as f:
            f.write(f'''
default_model="fixture"
[providers.fixture]
type="openai"
base_url="http://127.0.0.1:{self.server.server_port}/v1"
api_key="fixture"
[models.fixture]
provider="fixture"
model="fixture"
max_context_size=262144
''')
        env = dict(HOME=str(home), TMPDIR=str(home), PATH="/usr/bin:/bin",
                   GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file")
        policy = f"""(version 1)(allow default)(deny network*)
        (allow network-outbound (remote ip "localhost:{self.server.server_port}"))
        (deny file-write*)(allow file-write* (subpath (param "ROOT")) (literal "/dev/null"))
        (deny file-read-data (subpath "/Users"))"""
        self.server.requests = []
        self.server.target = target
        self.server.main = self.main
        self.server.calls = ([("Read", {}), ("Edit", dict(old_string="seed", new_string="changed"))]
                             if edit else [("Write", dict(content="changed", mode="overwrite"))])
        if active:
            init = shlex.join([str(self.release / "plugin/bin/deliver-engine"), "init",
                               "--host", "kimi-code", "--config", str(self.data / "config.json"),
                               "--base", "main", "--route", "light", "--order", "tests-first"])
            if active == "legacy":
                init = """test -n "$KIMI_CODE_SESSION_ID" && printf '{"session_id":"%s","current":1}' "${KIMI_CODE_SESSION_ID:-$DELIVER_SESSION_ID}" > .agents/deliver/progress.json"""
            elif active == "interrupted":
                init += " && mv .agents/deliver/progress.json .agents/deliver/progress.saved"
            self.server.calls.insert(0, ("Bash", dict(command=init)))
        command = [] if sys.platform == "linux" else [
            "/usr/bin/sandbox-exec", "-D", f"ROOT={self.root}", "-p", policy]
        command += [self.launcher, "launch", self.store, name, "kimi", CLI, "--", "acp"]
        p = subprocess.Popen(command, cwd=self.work, env=env, text=True, start_new_session=True,
                             stdin=-1, stdout=-1, stderr=-1)
        timer = threading.Timer(45, p.kill)
        timer.start()
        try:
            send(p, id=1, method="initialize", params=dict(protocolVersion=1, clientCapabilities={}))
            receive(p, 1)
            send(p, id=2, method="session/new", params=dict(cwd=str(self.work), mcpServers=[]))
            sid = receive(p, 2)["sessionId"]
            for line in p.stdout:
                event = json.loads(line).get("params", {}).get("update", {})
                if event.get("sessionUpdate") == "available_commands_update":
                    self.assertIn("skill:deliver", [x["name"] for x in event["availableCommands"]])
                    break
            else:
                self.fail("missing skill announcement")
            send(p, id=3, method="session/prompt", params=dict(sessionId=sid,
                 prompt=[dict(type="text", text="/skill:deliver fixture")]))
            updates = []
            self.assertEqual(receive(p, 3, updates)["stopReason"], "end_turn")
        finally:
            timer.cancel()
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGKILL)
            p.communicate(timeout=10)
        self.assertFalse(self.server.calls)
        self.assertIn("## Select workflow", json.dumps(self.server.requests))
        if active:
            files = {"legacy": ["progress.json"], "interrupted": ["state.json", "progress.saved"]}
            if active == "interrupted":
                self.assertFalse((self.data / "progress.json").exists())
            for file in files.get(active, ("progress.json", "state.json")):
                doc = self.data / file
                self.assertEqual(json.loads(doc.read_bytes())["session_id"], sid)
        tool = "Edit" if edit else "Write"
        final = [e for e in updates if e.get("toolCallId", "").endswith("call_" + tool)
                 and e.get("status") in ("completed", "failed")]
        blocked = active and not target.resolve().is_relative_to(self.work)
        self.assertEqual([e["status"] for e in final], ["failed" if blocked else "completed"])
        if blocked:
            self.assertIn("Blocked by deliver worktree guard", json.dumps(final))

    def test_recovered_main(self):
        # Reconstruct only from public material, then exercise the pinned release
        # while the default has been rolled back to version one.
        self.store = self.root / "recovered store"
        self.addCleanup(update.writable, self.store)
        kit, first, second = [self.root / n for n in ("rescue.kit", "first", "second")]
        with tempfile.TemporaryDirectory() as keys:
            key, rescue = Path(keys) / "key", Path(keys) / "rescue"
            update.keypair(key)
            update.keypair(rescue)
            kit.write_bytes(update.bootstrap(self.launcher, key.with_suffix(".der"),
                                              rescue.with_suffix(".der"), 1))
            update.seal(update.pack(update.PREVIOUS, 1), key, first)
            update.seal(update.pack(update.CURRENT, 2), key, second)
        inventory = {p: update.fixture.sha(p) for p in (self.launcher, kit, first, second)}

        def run(action, *args):
            return subprocess.check_output([self.launcher, action, self.store, *args], text=True,
                                           env=dict(HOME=str(self.root), PATH="/nonexistent")).strip()

        def restore():
            self.assertEqual({p: update.fixture.sha(p) for p in inventory}, inventory)
            run("bootstrap", kit, inventory[kit])
            previous = run("install", first)
            self.release = Path(run("install", second))
            profile = self.profile("recovered")
            run("select", "1")
            self.assertEqual(run("verify"), previous)
            self.assertEqual(run("pin", "recovered"), str(self.release))
            return (profile / ".kimi-code/config.toml").read_bytes()

        header = restore()
        update.writable(self.store)
        shutil.rmtree(self.store)
        self.assertEqual(restore(), header)
        target = self.main / "recovered"
        self.attempt("recovered", target, True)
        self.assertFalse(target.exists())

    def test_legacy_main(self):
        target = self.main / "legacy"
        self.attempt("legacy", target, "legacy")
        self.assertFalse(target.exists())

    def test_missing_progress(self):
        target = self.main / "interrupted"
        self.attempt("interrupted", target, "interrupted")
        self.assertFalse(target.exists())

    def test_edit_main(self):
        target = self.main / "editmain"
        target.write_text("seed")
        self.attempt("editmain", target, True, edit=True)
        self.assertEqual(target.read_text(), "seed")

    def test_edit_work(self):
        target = self.work / "editwork"
        target.write_text("seed")
        self.attempt("editwork", target, True, edit=True)
        self.assertEqual(target.read_text(), "changed")

    def test_link(self):
        self.attempt("alias", self.work / "link/through", True)
        self.assertFalse((self.main / "through").exists())

    def test_control(self):
        self.attempt("control", self.main / "control", False)
        self.assertEqual((self.main / "control").read_text(), "changed")

    def test_work(self):
        self.attempt("work", self.work / "allowed", True)
        self.assertEqual((self.work / "allowed").read_text(), "changed")

    def test_main(self):
        self.attempt("blocked", self.main / "blocked", True)
        self.assertFalse((self.main / "blocked").exists())


if __name__ == "__main__":
    unittest.main()
