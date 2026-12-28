"""Opt-in macOS and isolated Linux tests of staged packages in local client profiles. No user installation."""

import argparse
import ctypes
import hashlib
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
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hosts122 as host
from stage123 import stage

HERE = Path(__file__).resolve().parent


class Replies(host.Replies):
    def do_POST(self):
        if not self.path.endswith("/chat/completions"):
            return super().do_POST()
        data = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.expanded = all(
            label in data
            for label in (
                b"## Select workflow",
                b"## Current action",
                b"deliver-engine mode",
            )
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for delta, reason in [
            (dict(role="assistant", content="Done"), None),
            ({}, "stop"),
        ]:
            chunk = dict(
                id="chatcmpl-fixture",
                object="chat.completion.chunk",
                created=1,
                model="fixture",
                choices=[dict(index=0, delta=delta, finish_reason=reason)],
            )
            self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
        self.wfile.write(b"data: [DONE]\n\n")


def prompt(p, session):
    request = dict(
        jsonrpc="2.0",
        id=3,
        method="session/prompt",
        params=dict(
            sessionId=session, prompt=[dict(type="text", text="/skill:deliver fixture")]
        ),
    )
    print(json.dumps(request), file=p.stdin, flush=True)
    received = False
    for line in p.stdout:
        event = json.loads(line)
        if event.get("id") == 3:
            assert (
                event.get("result", {}).get("stopReason") == "end_turn" and received
            ), event
            return
        update = event.get("params", {}).get("update", {})
        if update.get("sessionUpdate") == "agent_message_chunk" and "Done" in update[
            "content"
        ].get("text", ""):
            received = True
    raise RuntimeError("no response from Kimi")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def swap(a, b):
    # macOS RENAME_SWAP. Both trees are under the same disposable parent.
    rename = ctypes.CDLL(None, use_errno=True).renamex_np
    if rename(os.fsencode(a), os.fsencode(b), 2) != 0:
        raise OSError(ctypes.get_errno(), "renamex_np")


def link_profiles(active, url):
    home = host.home
    for name in (".codex", ".kimi-code", ".gemini/config/plugins"):
        (home / name).mkdir(parents=True, exist_ok=True)
    (home / ".codex/skills").symlink_to(active / "codex/skills")
    shutil.copyfile(active / "codex/hooks.json", home / ".codex/hooks.json")
    (home / ".kimi-code/skills").symlink_to(active / "kimi/skills")
    (home / ".gemini/config/plugins/deliver").symlink_to(active / "antigravity")
    (home / ".kimi-code/config.toml").write_text(f'''default_model="fixture"
[providers.fixture]
type="openai"
base_url="{url}/v1"
api_key="fixture"
[models.fixture]
provider="fixture"
model="fixture"
max_context_size=64000
''')


def discover(active, server, phase, *, signed=False, launched=False):
    cli = host.options
    engine = active / "plugin/bin/deliver-engine"
    result = {}

    def test(name, fn):
        try:
            result[name] = fn()
            print(name, result[name], flush=True)
        except Exception:
            import traceback

            traceback.print_exc()
            result[name] = False

    def kimi():
        server.expanded = False
        assert host.rpc("kimi", on_discovery=prompt), "skill:deliver missing"
        assert server.expanded, "skill instructions missing in local request"
        return dict(acp="skill:deliver", expanded=True, local_reply=True)

    def codex():
        def rpc():
            return host.rpc(
                "codex", installed_skill=active / "codex/skills/deliver/SKILL.md"
            )

        assert (host.home / ".codex/hooks.json").read_bytes() == (
            active / "codex/hooks.json"
        ).read_bytes()
        hook = rpc()
        assert shlex.split(hook["command"]) == [str(engine), "chat-gate", "codex"]
        diag = json.loads(
            host.command(engine, "doctor", DELIVER_CODEX_CLI=str(cli.codex))
        )
        assert diag["codex_hook"]["status"] == hook["trustStatus"], diag
        before = hook["trustStatus"]
        if phase == "install":
            assert before == "untrusted"
        elif launched:
            assert before == "trusted", before
        elif signed:
            assert before == "modified", before
        if phase == "install" or signed:
            (host.home / ".codex/config.toml").write_text(f'''model_provider="fixture"
model="gpt-5"
[model_providers.fixture]
name="fixture"
base_url="{server.url}/v1"
wire_api="responses"
[hooks.state.{json.dumps(hook["key"])}]
trusted_hash="{hook["currentHash"]}"
''')
        assert rpc()["trustStatus"] == "trusted"
        server.calls = 0
        out = host.command(cli.codex, "exec", "--ephemeral", "--json", "fixture")
        assert server.calls and "Done" in out
        return dict(skill=True, name=hook["observed_skill"], before=before, after="trusted", local_reply=True)

    def agy():
        rows = json.loads(host.command(cli.agy, "plugin", "list", "--json"))
        (plugin,) = [r for r in rows if r["name"] == "deliver" and r["enabled"]]
        assert sorted(plugin["agents"]) == sorted(
            p.stem for p in (active / "plugin/agents").glob("*.md")
        )
        validation = host.command(
            cli.agy, "plugin", "validate", active / "antigravity", "--strict", "--json"
        )
        info = json.loads(validation)
        assert info["components"]["skills"] == 1 and info["components"]["agents"] == 5
        assert all(item["severity"] == "note" for item in info["findings"])
        return dict(version=plugin["version"], strict=True, agents=5)

    def claude():
        plugin = [] if launched else ["--plugin-dir", active / "plugin"]
        rows = json.loads(
            host.command(
                cli.claude,
                *plugin,
                "plugin",
                "list",
                "--json",
            )
        )
        (item,) = [r for r in rows if r["id"] == "deliver@inline" and r["enabled"]]
        for deny in [False, True]:
            server.calls = 0
            server.target = host.repo / ("target-" + phase + str(deny))
            sid = server.sid if deny else str(uuid.uuid4())
            answer = host.command(
                cli.claude,
                *plugin,
                "-p",
                "fixture",
                "--no-session-persistence",
                "--session-id",
                sid,
                "--model",
                "sonnet",
                "--allowedTools",
                "Write",
                "--output-format",
                "json",
                ANTHROPIC_API_KEY="fixture",
                ANTHROPIC_BASE_URL=server.url,
            )
            assert (
                server.calls >= 2
                and "Done" in answer
                and server.target.exists() != deny
            ), (deny, server.calls, server.target.exists(), answer[-180:])
            if not deny:
                server.target.unlink()
        server.target = None
        return dict(version=item["version"], write_control=True, guard=True)

    for name, fn in (
        ("kimi", kimi),
        ("codex", codex),
        ("agy", agy),
        ("claude", claude),
    ):
        test(name, fn)
    return result


class Flow:
    def __init__(self, active, name, sid, client, *, legacy=False):
        self.engine = active / "plugin/bin/deliver-engine"
        self.sid = sid
        self.work = host.root / name
        self.data = self.work / ".agents/deliver"
        self.path = self.data / "state.json"
        self.env = dict(
            DELIVER_SESSION_ID=sid, CODEX_THREAD_ID=sid, DELIVER_NOTIFY_DRY_RUN="1"
        )
        host.command("git", "worktree", "add", "-qb", "feature/" + name, self.work)
        self.data.mkdir(parents=True)
        (self.data / "plan.md").write_text("confirmed")
        cfg = self.data / "config.json"
        cfg.write_text(
            json.dumps(
                dict(
                    product=["product"],
                    tests=["test.txt"],
                    test=[str(host.root / "suite")],
                    expected_failure="broken",
                    regression=dict(
                        format="junit", id="target", path="test.txt", targeted=True
                    ),
                )
            )
        )
        if legacy:
            cfg.write_text(
                json.dumps(
                    dict(
                        product=["product"],
                        tests=["test.py"],
                        test=["python3", "-B", "test.py"],
                        expected_failure="broken",
                    )
                )
            )
        self.call(
            "init",
            "--host",
            client,
            "--config",
            cfg,
            "--base",
            "main",
            "--route",
            "light",
            "--order",
            "tests-first",
        )
        if legacy:
            (self.work / "test.py").write_text(
                "from pathlib import Path\nassert Path('product').read_text() == 'fixed', 'broken'\n"
            )
        else:
            (self.work / "test.txt").write_text("fixed")
        self.action("red")
        (self.work / "product").write_text("fixed")
        self.action("implement")
        assert self.state()["step"] == "green"

    def state(self):
        return json.loads(self.path.read_bytes())

    def call(self, *args, wait=True, **env):
        repo = host.repo
        try:
            host.repo = self.work
            if wait:
                return json.loads(host.command(self.engine, *args, **self.env, **env))
            return host.run(self.engine, *args, **self.env, **env)
        finally:
            host.repo = repo

    def event(self, kind):
        s = self.state()
        return (
            "event",
            kind,
            "--flow",
            s["flow_id"],
            "--rev",
            str(s["revision"]),
            "--id",
            kind,
        )

    def action(self, kind):
        return self.call(*self.event(kind))

    def files(self):
        return {
            str(p.relative_to(self.work)): sha(p)
            for p in self.work.rglob("*")
            if p.is_file()
        }

    def resume(self):
        before = self.path.read_bytes()
        s = self.state()
        assert s["session_id"] == self.sid
        for cmd in ("resume", "next"):
            result = self.call(cmd)
            assert all(result[k] == s[k] for k in ("flow_id", "revision", "step"))
        assert self.path.read_bytes() == before
        return s["step"]

    def review(self):
        view = self.call("next")
        assert view["step"] == "review"
        for role, name in view["reports"].items():
            report = self.work / name
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text(
                json.dumps(
                    dict(
                        view["report_fields"],
                        reviewer=role,
                        verdict="NO_OBJECTIONS",
                        issues=[],
                    )
                )
            )
        self.action("review")
        assert self.resume() == "gate_b"


def switch(active, spare, flows, expected, *, fault=False, activate=None):
    flow = flows[-1]
    progress = flow.data / "progress.json"
    initial = json.loads(progress.read_bytes())["current"]
    args = flow.event("green")
    state = flow.state()
    ready = flow.work.parent / (flow.work.name + "-ready")
    done = ready.with_suffix(".done")
    p = flow.call(*args, wait=False, PROBE_READY=str(ready))
    try:
        for _ in range(300):
            if ready.exists() or p.poll() is not None:
                break
            time.sleep(0.05)
        if not ready.exists():
            raise RuntimeError(("GREEN did not reach barrier", p.returncode))
        assert p.poll() is None
        before = [f.files() for f in flows]
        if activate is None:
            assert sha(spare / "plugin/bin/deliver-engine") == expected
            swap(active, spare)
        else:
            activate()
        assert sha(active / "plugin/bin/deliver-engine") == expected
        assert before == [f.files() for f in flows] and p.poll() is None
    finally:
        done.touch()
        out, err = p.communicate(timeout=40)
    if fault:
        assert p.returncode != 0 and "ImportError" in err and "measurement" in err, err
        assert json.loads(progress.read_bytes())["current"] == initial
    else:
        assert p.returncode == 0, (err, out)
    after = flow.state()
    assert after["revision"] == state["revision"] + 1 and after["step"] == "review"
    assert after["journal"][:-1] == state["journal"]
    assert after["journal"][-1]["event_id"] == "green"
    before = flow.path.read_bytes()
    assert flow.call(*args)["duplicate"] is True
    assert json.loads(progress.read_bytes())["current"] == initial + 1
    metric = (
        host.repo
        / ".git/deliver-metrics"
        / (hashlib.sha256(state["flow_id"].encode()).hexdigest() + ".json")
    )
    assert json.loads(metric.read_bytes())["revision"] == after["revision"]
    assert flow.path.read_bytes() == before
    return [f.resume() for f in flows]


def lifecycle(root, cli, server):
    active = root / "active"
    spare = root / "spare"

    def git(*args):
        return host.command("git", *args)

    (host.repo / "product").write_text("initial")
    (host.repo / ".gitignore").write_text(".agents/\n")
    git("add", ".")
    git(
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=t@example.invalid",
        "commit",
        "-qm",
        "seed",
    )
    if cli.signed:
        from signed123 import Store, UPDATER

        store = Store(root, cli, host.home)
        try:
            rows = phases(store.current, None, cli, server, store)
            return rows, dict(
                updater_sha256=sha(UPDATER),
                foreign_signature_rejected=True,
                successor_accepted_after_rotation=True,
            )
        finally:
            store.cleanup()
    mixed = bridge(root, cli)
    stage(cli.previous, root / "build", active)
    (root / "build").rename(active)
    return phases(active, spare, cli, server), mixed


def phases(active, spare, cli, server, store=None):
    link_profiles(active, server.url)
    if store:
        store.prepare("one")
    old, new = sha(cli.previous), sha(cli.current)
    server.sid = str(uuid.uuid4())
    flows = [
        Flow(store.run("pin", "one") if store else active, "one", server.sid, "claude")
    ]
    rows = []
    for phase, digest in [("install", old), ("update", new), ("rollback", old)]:
        if phase == "update" and not store:
            stage(cli.current, spare, active)
        if phase == "rollback":
            if store:
                pinned_home = store.run("resume-profile", "two")
            flows.append(
                Flow(
                    store.run("pin", "two") if store else active,
                    "two",
                    str(uuid.uuid4()),
                    "codex",
                )
            )
        evidence = {}
        if phase != "install":
            print("switch", phase, flush=True)
            activate = None
            if store:

                def activate():
                    evidence["live_codex"] = store.switch_live(host, phase)

            steps = switch(active, spare, flows, digest, activate=activate)
        else:
            steps = [flows[0].resume()]
        release = active
        if store:
            number = 2 if phase == "update" else 1
            release = store.verify(number)
            if phase == "install":
                hook = host.home / ".codex/hooks.json"
                snapshot = hook.read_bytes(), flows[0].files()
                store.run("install", store.second, reject=True)
                assert snapshot == (hook.read_bytes(), flows[0].files())
                store.verify(1)
            else:
                store.refresh_codex(release)
            pins = {}
            for f, expected in zip(flows, [old, new]):
                pinned = store.run("pin", f.work.name)
                home = store.run("resume-profile", f.work.name)
                assert (home / "plugin").resolve() == pinned / "plugin"
                assert pinned / "plugin/bin/deliver-engine" == f.engine
                assert sha(f.engine) == expected
                pins[f.work.name] = int(pinned.name)
            if phase == "rollback":
                assert store.run("pin", "three") == release
                pins["three"] = number
            if phase == "update":
                store.prepare("two")
            elif phase == "rollback":
                store.prepare("three")
            evidence.update(sequence=number, pins=pins)
        else:
            assert sha(flows[0].engine) == digest
        before = [f.files() for f in flows]
        checks = discover(release, server, phase, signed=bool(store))
        assert all(checks.values()) and before == [f.files() for f in flows]
        for base in [
            active / "plugin",
            active / "antigravity",
            host.home / ".kimi-code/skills/deliver",
            host.home / ".codex/skills/deliver",
        ]:
            binary = base / "bin/deliver-engine"
            assert (
                sha(binary) == digest
                and json.loads(host.command(binary, "mode"))["mode"] == "enforce"
            )
        if phase != "install":
            flows[-1].review()
        if store and phase == "rollback":
            flow = flows[-1]
            snapshot = flow.files()
            assert "chat_binding" not in flow.call("next")
            original_home = host.home
            try:
                host.home = pinned_home
                assert flow.call("next")["chat_binding"]
            finally:
                host.home = original_home
            assert snapshot == flow.files()
            evidence["codex_gate_binding"] = dict(shared=False, pinned=True)
        if store:
            snapshot = [f.files() for f in flows]
            names = {
                "install": ["one"],
                "update": ["one", "two"],
                "rollback": ["two", "three"],
            }[phase]
            evidence["launched"] = {
                name: store.clients(name, host, server, discover) for name in names
            }
            assert snapshot == [f.files() for f in flows]
        rows.append(
            dict(
                phase=phase,
                sha256=digest,
                clients=checks,
                **evidence,
                steps_after_switch=steps,
                steps=[f.resume() for f in flows],
            )
        )
    assert [f.resume() for f in flows] == ["gate_b", "gate_b"]
    assert not host.command("git", "status", "--porcelain")
    return rows


REFERENCE = "72239d5831256c8a9e9bacc83c49cdbfcff894c4"


def bridge(root, cli):
    """Only on the fixture repository. No installer is involved."""
    active, spare = root / "baseline", root / "candidate"
    plugin = active / "plugin"
    plugin.mkdir(parents=True)
    ref = subprocess.check_output(
        [
            "git",
            "archive",
            REFERENCE,
            ".claude-plugin",
            "agents",
            "bin",
            "lib",
            "hooks",
            "docs",
            "skills",
            "schemas",
        ],
        cwd=HERE.parents[1],
    )
    subprocess.run(["tar", "-xf", "-", "-C", plugin], input=ref, check=True)
    stage(cli.current, spare, active)
    old = sha(plugin / "bin/deliver-engine")
    (host.tools / "python3").symlink_to(sys.executable)
    (host.tools / "jq").symlink_to(shutil.which("jq"))
    print("fault during in-place replacement", flush=True)
    interrupted = Flow(active, "interrupted", str(uuid.uuid4()), "claude")
    assert switch(active, spare, [interrupted], sha(cli.current), fault=True) == [
        "review"
    ]
    interrupted.review()
    # Keep every version at a fixed real path, only exchange symlinks.
    python, rust = spare, active
    active, spare = root / "selected", root / "other"
    active.symlink_to(python)
    spare.symlink_to(rust)
    flows = [Flow(active, "python-first", str(uuid.uuid4()), "claude")]
    legacy = Flow(active, "legacy", str(uuid.uuid4()), "claude", legacy=True)
    original = legacy.path.read_bytes()
    print("python -> rust", flush=True)
    assert switch(active, spare, flows, sha(cli.current)) == ["review"]
    args = legacy.event("green")
    attempted = legacy.call(*args, wait=False)
    _, err = attempted.communicate(timeout=30)
    assert attempted.returncode == 1 and "regression_report_required" in err, err
    assert legacy.path.read_bytes() == original
    flows[0].review()
    flows.append(Flow(active, "rust-first", str(uuid.uuid4()), "claude"))
    print("rust -> python", flush=True)
    assert switch(active, spare, flows, old) == ["gate_b", "review"]
    flows[-1].review()
    assert legacy.path.read_bytes() == original
    legacy.call(*args)
    legacy.review()
    steps = [f.resume() for f in flows]
    assert steps == ["gate_b", "gate_b"]
    (host.tools / "python3").unlink()
    (host.tools / "jq").unlink()
    return dict(
        reference=REFERENCE,
        steps=steps,
        in_place_import_failure_recovered=True,
        legacy_script_rejected_and_resumed=legacy.state()["step"],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("kimi", "codex", "previous"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument(
        "--current",
        type=Path,
        default=HERE.parents[1] / "engine-rs/target/release/deliver-engine",
    )
    parser.add_argument("--signed", action="store_true")
    cli = host.options = parser.parse_args()
    cli.claude = Path(shutil.which("claude")).resolve()
    cli.agy = Path(shutil.which("agy")).resolve()
    linux = sys.platform == "linux"
    if not __debug__ or (not linux and sys.platform != "darwin"):
        parser.error("requires macOS or isolated Linux and assertions")
    if linux:
        import socket
        if (not cli.signed or not Path("/.dockerenv").exists() or os.getuid() == 0
                or {name for _, name in socket.if_nameindex()} != {"lo"}):
            parser.error("requires unprivileged --network none Docker and --signed")
    assert sha(cli.previous) != sha(cli.current)
    signal.alarm(900)
    with (
        tempfile.TemporaryDirectory() as tmp,
        http.server.ThreadingHTTPServer(("127.0.0.1", 0), Replies) as server,
    ):
        host.root = root = Path(tmp).resolve()
        host.home, host.repo, host.tools = root / "home", root / "repo", root / "tools"
        for path in (host.home, host.repo, host.tools):
            path.mkdir()
        for name in "git bash sh cat env uname pwd dirname basename date stat sed cp mv ln mkdir mktemp rm true".split():
            (host.tools / name).symlink_to(shutil.which(name))
        host.policy = f'''(version 1)(allow default)(deny network*)
        (allow network-outbound (remote ip "localhost:{server.server_port}"))
        (deny file-write*)(allow file-write* (subpath (param "ROOT")) (literal "/dev/null"))
        (deny file-read-data (subpath "/Users"))(allow file-read-data (literal "{cli.claude}") (literal "{cli.agy}"))'''
        if linux:
            host.policy = None  # isolation is provided by the disposable container
        server.url = f"http://127.0.0.1:{server.server_port}"
        server.calls = 0
        server.target = None
        threading.Thread(target=server.serve_forever, daemon=True).start()
        host.command("git", "init", "-qb", "main")
        versions = {
            name: host.command(getattr(cli, name), "--version").strip()
            for name in ("kimi", "claude", "codex", "agy")
        }
        print(versions, flush=True)
        try:
            if linux:
                shutil.copy2("/tmp/suite", root / "suite")
            else:
                subprocess.run(
                    [
                        "rustc", "--edition", "2021", HERE / "probe123.rs",
                        "-o", root / "suite",
                    ],
                    check=True,
                )
            rows, mixed = lifecycle(root, cli, server)
            print(
                json.dumps(
                    dict(
                        versions=versions,
                        rows=rows,
                        **{"signed" if cli.signed else "mixed": mixed},
                        kimi_sha256=sha(cli.kimi),
                    )
                ),
                flush=True,
            )
        finally:
            server.shutdown()


if __name__ == "__main__":
    main()
