"""Only inside the disposable Linux container in receipts97.sh."""
import http.server
import json
import os
from pathlib import Path
import pwd
import subprocess
import threading
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

import codex97 as base

CLI = Path("/tmp/codex")
ENGINE = base.ROOT / "engine-rs/target/release/deliver-engine"
ACCOUNT = Path("/nonexistent")


class Chat(base.Trial):
    def prepare(self, server, profile):
        self.server = server
        self.host = "codex"
        self.codex = True
        self.terminal = False
        self.order = "tests-first"
        self.engine = ENGINE
        self.suite = Path("/tmp/suite")
        self.launch = [CLI]
        self.prefix = []
        self.profile = profile
        profile.mkdir(mode=0o700)
        self.env.update(CODEX_HOME=str(profile), DELIVER_NOTIFY_DRY_RUN="1")
        self.command = f"{ENGINE} chat-gate codex"
        hooks = dict(UserPromptSubmit=[dict(hooks=[dict(type="command", command=self.command)])])
        (profile / "hooks.json").write_text(json.dumps(dict(hooks=hooks)))
        config = profile / "config.toml"
        config.write_text(f'''model_provider="fixture"
model="gpt-5"
[model_providers.fixture]
name="fixture"
base_url="http://127.0.0.1:{server.server_port}/v1"
wire_api="responses"
''')
        entry = self.registration()
        self.assertEqual(entry["trustStatus"], "untrusted")
        with config.open("a") as out:
            out.write(f'[hooks.state.{json.dumps(entry["key"])}]\ntrusted_hash="{entry["currentHash"]}"\n')
        self.assertEqual(self.registration()["trustStatus"], "trusted")

    def start_gate(self):
        self.turn("fixture", True)
        (self.path,) = self.profile.glob(f"sessions/*/*/*/rollout-*-{self.sid}.jsonl")
        self.link = self.path  # Host.turn expects this field. No filesystem link.
        self.identity = self.path.stat().st_ino
        self.env["CODEX_THREAD_ID"] = self.sid
        self.gate(notifications=False)
        self.state = self.data / "state.json"
        self.initial = self.state.read_bytes()

    def turn(self, text, first=False):
        super().turn(text, first)
        if not first:
            self.assertEqual(self.path.resolve(strict=True), self.path)
            self.assertEqual(self.path.stat().st_nlink, 1)
            self.assertEqual(self.path.stat().st_ino, self.identity)

    def verify(self, standard):
        self.start_gate()
        self.turn("approve " + base.decisions.token(self.read()))
        self.unchanged()
        self.assertIn("approve " + base.decisions.token(self.read()), self.path.read_text())
        if not standard:
            self.denied("host_message_not_verified")
            return "host_message_not_verified"
        self.call("sync-chat")
        result = self.read()
        self.assertEqual(result["step"], "publish")
        entry = result["journal"][-1]
        self.assertEqual(entry["source"], "chat_hook")
        self.assertEqual(entry["evidence"]["decision_session"], self.sid)
        self.assertEqual(self.engine_call("sync-chat")[0], 1)
        self.assertEqual(self.read(), result)
        self.assert_main_intact()
        return "approved_once"


def main():
    if (os.getuid() != 65534 or pwd.getpwuid(os.getuid()).pw_dir != str(ACCOUNT)
            or not ACCOUNT.is_mount() or any(ACCOUNT.iterdir())
            or base.digest(CLI) != "d18547f82cd1c96d6610efd397cf313a64da3803bc2ee037fe20002ff65d624e"):
        raise RuntimeError("expected disposable empty Linux home and pinned Codex")
    version = subprocess.check_output([CLI, "--version"], text=True).strip()
    if version != "codex-cli 0.180.0":
        raise RuntimeError(version)
    for standard in (False, True):
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), base.submit.Server) as server:
            server.question = server.target = None
            server.calls = 0
            threading.Thread(target=server.serve_forever, daemon=True).start()
            host = Chat()
            try:
                host.setUp()
                host.prepare(server, (ACCOUNT if standard else host.root) / ".codex")
                result = host.verify(standard)
                print(json.dumps(dict(account=standard, version=version, engine=base.digest(ENGINE),
                                      cli=base.digest(CLI), links=host.path.stat().st_nlink,
                                      result=result)), flush=True)
            finally:
                host.doCleanups()
                server.shutdown()


if __name__ == "__main__":
    main()
