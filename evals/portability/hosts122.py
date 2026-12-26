"""Offline macOS host checks. Only synthetic requests, local replies and disposable profiles."""
import argparse
import http.server
import json
import signal
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import threading
import uuid

import prepare122


class Replies(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.events = []
        if "/messages" in self.path:
            self.server.calls += 1
            write = self.server.target is not None and self.server.calls == 1
            self.emit("message_start", message=dict(id="msg_test", type="message", role="assistant",
                      model="claude-sonnet-4-6", content=[], usage=dict(input_tokens=10, output_tokens=1)))
            if write:
                block = dict(type="tool_use", id="toolu_test", name="Write", input={})
                delta = dict(type="input_json_delta", partial_json=json.dumps(
                    dict(file_path=str(self.server.target), content="fixture")))
            else:
                block = dict(type="text", text="")
                delta = dict(type="text_delta", text="Done")
            self.emit("content_block_start", index=0, content_block=block)
            self.emit("content_block_delta", index=0, delta=delta)
            self.emit("content_block_stop", index=0)
            self.emit("message_delta", delta=dict(stop_reason="tool_use" if write else "end_turn",
                      stop_sequence=None), usage=dict(output_tokens=5))
            self.emit("message_stop")
        elif "/responses" in self.path:
            self.server.calls += 1
            self.emit("response.created", response=dict(id="resp_122"))
            self.emit("response.output_item.done", item=dict(type="message", id="msg_122", role="assistant",
                      content=[dict(type="output_text", text="Done")]))
            self.emit("response.completed", response=dict(id="resp_122", status="completed", output=[]))
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write("".join(self.events).encode())

    def emit(self, event, **fields):
        self.events.append(f"event: {event}\ndata: {json.dumps(dict(type=event, **fields))}\n\n")


def run(*args, **extra):
    env = dict(HOME=str(home), TMPDIR=str(root), PATH=str(tools), CODEX_HOME=str(home / ".codex"),
               CLAUDE_CODE_TMPDIR=str(root), CLAUDE_TMPDIR=str(root),
               CLAUDE_CONFIG_DIR=str(home / ".claude"), CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
               DISABLE_AUTOUPDATER="1", GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file", **extra)
    prefix = [] if policy is None else ["/usr/bin/sandbox-exec", "-D", f"ROOT={root}", "-p", policy]
    return subprocess.Popen([*prefix, *args],
                            cwd=repo, env=env, stdin=-1, stdout=-1, stderr=-1, text=True)


def command(*args, **env):
    p = run(*args, **env)
    try:
        out, err = p.communicate(timeout=50)
    except subprocess.TimeoutExpired:
        p.kill()
        p.communicate()
        raise
    if p.returncode:
        raise RuntimeError((p.returncode, out[-400:], err[-500:]))
    return out


def rpc(client, *, installed_skill=None, on_discovery=None):
    codex = client == "codex"
    p = run(getattr(options, client), "app-server" if codex else "acp")
    requests = ([("initialize", dict(clientInfo=dict(name="deliver", version="1"),
                                     capabilities=dict(experimentalApi=True))),
                 ("skills/list", {}), ("hooks/list", {})] if codex else
                [("initialize", dict(protocolVersion=1, clientCapabilities={})),
                 ("session/new", dict(cwd=str(repo), mcpServers=[]))])
    data = []
    try:
        for i, (method, params) in enumerate(requests):
            print(json.dumps(dict(jsonrpc="2.0", id=i, method=method, params=params)), file=p.stdin, flush=True)
            for line in p.stdout:
                event = json.loads(line)
                if event.get("id") == i:
                    data.append(event["result"])
                    break
            else:
                raise RuntimeError(p.stderr.read()[-500:])
        if codex:
            names = ("deliver", "deliver:deliver") if installed_skill else ("deliver",)
            skill, = [s for s in data[1]["data"][0]["skills"] if s["name"] in names and s["enabled"]]
            expected = home / ".codex/skills/deliver/SKILL.md"
            if installed_skill is None:
                assert Path(skill["path"]) == expected
            else:
                assert Path(skill["path"]).samefile(installed_skill) and expected.samefile(installed_skill)
            hook, = data[2]["data"][0]["hooks"]
            assert hook["enabled"] and hook["eventName"] == "userPromptSubmit"
            return dict(hook, observed_skill=skill["name"]) if installed_skill else hook
        for line in p.stdout:
            update = json.loads(line)["params"]["update"]
            if update["sessionUpdate"] == "available_commands_update":
                found = any(c["name"] == "skill:deliver" for c in update["availableCommands"])
                if found and on_discovery:
                    on_discovery(p, data[1]["sessionId"])
                return found
        raise RuntimeError("No ACP command list")
    finally:
        p.kill()
        p.communicate()


def discovery():
    rows = []
    conf = home / ".kimi-code/config.toml"
    conf.parent.mkdir(parents=True)
    conf.write_text(f'''default_model="fixture"
[providers.fixture]
type="openai"
base_url="{url}/v1"
api_key="fixture"
[models.fixture]
provider="fixture"
model="fixture"
max_context_size=64000
''')
    for i, bundle in enumerate((old, current, old)):
        install = bundle / "scripts/install.sh"
        command("/bin/bash", install, "--target", "codex", "--chat-approvals")
        command("/bin/bash", install, "--target", "kimi")
        hook = rpc("codex")
        assert shlex.split(hook["command"])[0] == str(bundle / "runtime/bin/python3.13")
        version = json.loads((bundle / ".claude-plugin/plugin.json").read_text())["version"]
        default = rpc("kimi")
        engine = home / ".codex/skills/deliver/bin/deliver-engine"
        status = json.loads(command(engine, "doctor", DELIVER_CODEX_CLI=str(options.codex)))
        observed = status["codex_hook"]["status"]
        expected = hook["trustStatus"]
        assert observed == expected, (observed, expected)
        assert status["checks"]["codex_hook_trusted"] == (observed == "trusted")
        if not i:
            # Simulate trust of only this fixture command in the temporary user profile.
            (home / ".codex/config.toml").write_text(
                f'[hooks.state.{json.dumps(hook["key"])}]\ntrusted_hash="{hook["currentHash"]}"\n')
            assert rpc("codex")["trustStatus"] == "trusted"
        for host in (".codex", ".kimi-code"):
            dest = home / host / "skills/deliver"
            assert (dest / "SKILL.md").read_bytes() == (bundle / "skills/deliver/SKILL.md").read_bytes()
            assert json.loads(command(dest / "bin/deliver-engine", "mode"))["mode"] == "legacy"
        rows.append(dict(version=version, codex_skill=True, codex_hook_trust=hook["trustStatus"],
                         doctor_trust=observed, kimi_default=default))
    command("/bin/bash", current / "scripts/install.sh", "--target", "codex", "--chat-approvals")
    return rows


def prompts(client):
    rows = {}
    directory = home / ".codex"
    hooks = directory / "hooks.json"
    original = json.loads(hooks.read_text())
    chat = original["hooks"]["UserPromptSubmit"][0]["hooks"][0]
    installed = chat["command"]
    if client == "claude":
        installed = shlex.join([str(current / "runtime/bin/python3.13"), "-IBS",
                                str(current / "hooks/chat-gate.py"), "claude"])
    cases = ["normal", "2", "1", "127"]
    if client == "codex":
        cases.insert(0, "untrusted")
    for case in cases:
        server.calls = 0
        marker = root / (client + "-submit-" + case)
        chat["command"] = f'echo ran > {shlex.quote(str(marker))}; ' + (
            installed if case in ("normal", "untrusted") else f"echo fixture-error >&2; exit {case}")
        if client == "claude":
            p = run(options.claude, "-p", "fixture", "--model", "sonnet", "--settings",
                    json.dumps(original), "--output-format", "json", ANTHROPIC_BASE_URL=url,
                    ANTHROPIC_API_KEY="fixture")
        else:
            hooks.write_text(json.dumps(original))
            hook = rpc("codex")
            trust = "" if case == "untrusted" else (
                f'[hooks.state.{json.dumps(hook["key"])}]\ntrusted_hash="{hook["currentHash"]}"\n')
            (directory / "config.toml").write_text(f'''model_provider="fixture"
model="gpt-5"
[model_providers.fixture]
name="fixture"
base_url="{url}/v1"
wire_api="responses"
{trust}
''')
            assert rpc("codex")["trustStatus"] == ("untrusted" if not trust else "trusted")
            p = run(options.codex, "exec", "--ephemeral", "--json", "fixture")
        out, err = p.communicate(timeout=45)
        rows[case] = dict(hook_ran=marker.exists(), requests=server.calls, client_exit=p.returncode,
                          received_reply="Done" in out)
        assert marker.exists() == (case != "untrusted")
        if case == "normal":
            assert server.calls and "Done" in out
    return rows


def claude_events():
    rows = {}
    session = root / "linked/.agents/deliver"
    session.mkdir(parents=True)
    manifest = json.loads((current / "hooks/hooks.json").read_text())
    guard = manifest["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    for case in ("allowed", "deny", "missing-sed", "missing-jq", "missing-git", "missing-bash", "1", "127"):
        sid = str(uuid.uuid4())
        server.calls = 0
        server.target = repo / ("target-" + case)
        (session / "progress.json").write_text(json.dumps(dict(session_id="other" if case == "allowed" else sid)))
        marker = root / ("seen-" + case)
        # --settings runs outside plugin discovery. Resolve the manifest placeholder here.
        cmd = guard.replace('${CLAUDE_PLUGIN_ROOT}', str(current))
        if case.startswith("missing-"):
            limited = reduced / case
            limited.mkdir()
            for tool in tools.iterdir():
                if tool.name != case.removeprefix("missing-"):
                    (limited / tool.name).symlink_to(tool)
            cmd = f'export PATH={shlex.quote(str(limited))}; ' + cmd
        elif case.isdigit():
            cmd = f"echo fixture-error >&2; exit {case}"
        cmd = f'( {cmd} ); rc=$?; echo "$rc" > {shlex.quote(str(marker))}; exit "$rc"'
        settings = dict(hooks=dict(PreToolUse=[dict(matcher="Write", hooks=[dict(type="command", command=cmd)])]))
        p = run(options.claude, "-p", "fixture", "--session-id", sid, "--model", "sonnet",
                "--allowedTools", "Write", "--settings", json.dumps(settings), "--output-format", "json",
                ANTHROPIC_BASE_URL=url, ANTHROPIC_API_KEY="fixture")
        out, err = p.communicate(timeout=50)
        if not marker.exists() or server.calls < 2 or p.returncode:
            raise RuntimeError((case, marker.exists(), server.calls, p.returncode, err[-400:], out[-400:]))
        if server.target.exists():
            assert server.target.read_text().strip() == "fixture"
        rows[case] = dict(hook_exit=int(marker.read_text()), requests=server.calls, client_exit=p.returncode,
                          wrote=server.target.exists())
    assert rows["allowed"]["wrote"]
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("codex", "kimi", "claude"):
        parser.add_argument("--" + name, type=Path, required=True)
    options = parser.parse_args()
    if not __debug__:
        parser.error("checks require assertions")
    signal.alarm(300)
    with tempfile.TemporaryDirectory() as temp, http.server.ThreadingHTTPServer(("127.0.0.1", 0), Replies) as server:
        root = Path(temp).resolve()
        home, repo, tools, reduced = [root / n for n in ("home", "repo", "tools", "limited")]
        current, old = root / "deliver", root / "old/deliver"
        for d in (home, repo, tools, reduced, old.parent):
            d.mkdir()
        prepare122.prepare("mac", root)
        for f, target in (("current", root), ("previous", old.parent)):
            subprocess.run(["tar", "-xzf", root / (f+".tar.gz"), "-C", target], check=True)
        shutil.copytree(current / "runtime", old / "runtime")
        for name in "bash sh git jq dirname basename date stat sed cat cp mv ln mkdir mktemp rm true env uname pwd".split():
            (tools / name).symlink_to(shutil.which(name))
        url = f"http://127.0.0.1:{server.server_port}"
        policy = f'''(version 1)(allow default)(deny network*)(allow network-outbound (remote ip "localhost:{server.server_port}"))
        (deny file-write*)(allow file-write* (subpath (param "ROOT")) (literal "/dev/null"))'''
        threading.Thread(target=server.serve_forever, daemon=True).start()
        command("/usr/bin/git", "init", "-qb", "main")
        command("/usr/bin/git", "-c", "user.name=Fixture", "-c", "user.email=t@example.invalid",
                "commit", "--allow-empty", "-qm", "seed")
        command("/usr/bin/git", "worktree", "add", "-qb", "fixture", root / "linked")
        versions = {host: command(getattr(options, host), "--version").strip()
                    for host in ("codex", "kimi", "claude")}
        report = dict(versions=versions, discovery=discovery())
        server.target = None
        report["submit"] = {name: prompts(name) for name in ("codex", "claude")}
        report["write"] = claude_events()
        server.shutdown()
        blockers = []
        if not all(row["kimi_default"] for row in report["discovery"]):
            blockers.append("kimi_skill_not_discovered")
        if any(row["wrote"] for case, row in report["write"].items()
               if case == "deny" or case.startswith("missing-")):
            blockers.append("main_write_allowed")
        if any(row["hook_exit"] != 2 for case, row in report["write"].items() if case.startswith("missing-")):
            blockers.append("hook_error_not_blocking")
        if any(rows["2"]["requests"] for rows in report["submit"].values()):
            blockers.append("submit_exit_2_ignored")
        print(json.dumps(dict(report, blockers=blockers), indent=2))
        if blockers:
            raise SystemExit(3)
