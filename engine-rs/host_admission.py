"""Opt-in Claude Code isolation fixture. Only the Rust controller can start the consumer."""

import http.server
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "evals/portability"))
from stop122 import Dialogue
from check_admission122 import respond

ENGINE = HERE / "target/debug/deliver-engine"
CASES = {
    "valid": "accepted",
    "corrected": "accepted",
    "missing": "assignment mismatch",
    "missing-file": "hook refused",
    "malformed": "hook refused",
    "schema": "hook refused",
    "stale": "stale report",
    "objections": "objections",
    "replaced": "report replaced",
    "skipped": "hook sequence",
    "exit-127": "hook refused",
    "two-roles": "accepted",
    "second-invalid": "hook refused",
}


def launch(plan, cli, case):
    task = SimpleNamespace(**json.loads(plan.read_bytes()))
    task.root, task.file, task.repo = map(Path, (task.root, task.file, task.repo))
    if case == "second-invalid" and task.fields["reviewer"] == "deliver-correctness-reviewer":
        case = "malformed"
    home = task.root / "profile"
    home.mkdir()
    plugin = task.root / "deliver"
    for folder in ("agents", ".claude-plugin", "bin", "hooks"):
        (plugin / folder).mkdir(parents=True)
    name = "agents/" + task.fields["reviewer"] + ".md"
    shutil.copyfile(HERE.parent / name, plugin / name)
    shutil.copyfile(HERE.parent / ".claude-plugin/plugin.json.in", plugin / ".claude-plugin/plugin.json")
    observer = plugin / "bin/deliver-engine"
    shutil.copy2(ENGINE, observer)
    command = shlex.join([str(observer), "subagent-stop", "--admission"])
    if case == "exit-127":
        command = "exit 127"
    hooks = (
        {}
        if case == "skipped"
        else dict(SubagentStop=[dict(hooks=[dict(type="command", command=command)])])
    )
    (plugin / "hooks/hooks.json").write_text(json.dumps(dict(hooks=hooks)))
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Dialogue) as server:
        server.requests = []

        def script(*args):
            block, delta = respond(task, case, *args)
            if case == "schema" and block.get("name") == "Write":
                data = json.loads(delta["partial_json"])
                data["content"] = json.dumps(dict(task.fields, verdict="OBJECTIONS", issues=[]))
                delta["partial_json"] = json.dumps(data)
            return block, delta

        server.respond = script
        threading.Thread(target=server.serve_forever, daemon=True).start()
        env = dict(
            HOME=str(home),
            TMPDIR=str(home),
            PATH="/usr/bin:/bin",
            CLAUDE_CONFIG_DIR=str(home / ".claude"),
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
            DISABLE_AUTOUPDATER="1",
            GIT_CONFIG_NOSYSTEM="1",
            GIT_ALLOW_PROTOCOL="file",
            ANTHROPIC_API_KEY="fixture",
            ANTHROPIC_BASE_URL=f"http://127.0.0.1:{server.server_port}",
        )
        policy = f"""(version 1)(allow default)(deny network*)
        (allow network-outbound (remote ip "localhost:{server.server_port}"))
        (deny file-read-data (subpath "/Users") (subpath (param "PRIVATE")))
        (allow file-read-data (literal (param "CLI")) (subpath (param "TASK")))
        (deny file-write*)(allow file-write* (subpath (param "HOME"))
            (subpath (param "REPORTS")) (literal "/dev/null"))"""
        prefix = ["/usr/bin/sandbox-exec"]
        for k, v in dict(
            HOME=home, PRIVATE=task.root.parent.parent, TASK=task.root, CLI=cli, REPORTS=task.file.parent
        ).items():
            prefix.extend(["-D", f"{k}={v}"])
        prefix.extend(["-p", policy])
        probe = subprocess.run(
            [
                *prefix,
                "/bin/sh",
                "-c",
                'if cat "$1" || /usr/bin/touch "$2" || /usr/bin/touch "$3" || /usr/bin/touch "$4"; then exit 1; fi; echo ok',
                "_",
                task.root.parent / "spent",
                task.repo / "candidate/probe",
                observer,
                task.root.parent.parent / "launched",
            ],
            cwd=task.repo,
            env=env,
            capture_output=True,
            timeout=5,
        )
        if probe.returncode or probe.stdout != b"ok\n":
            raise RuntimeError("isolation")
        prompt = f"Delegate one review to {task.role}. Return {task.message}. Fields {json.dumps(task.fields)}"
        proc = subprocess.Popen(
            [
                *prefix,
                cli,
                "-p",
                prompt,
                "--session-id",
                task.session,
                "--plugin-dir",
                plugin,
                "--setting-sources",
                "",
                "--model",
                "sonnet",
                "--tools",
                "Agent,Write,Read",
                "--allowedTools",
                "Agent",
                "Write",
                "Read",
                "--output-format",
                "stream-json",
                "--verbose",
                "--include-hook-events",
            ],
            cwd=task.repo,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=-1,
            stderr=-1,
        )
        output, error = proc.communicate()
        server.shutdown()
        if proc.returncode:
            raise RuntimeError((proc.returncode, error[-300:]))
    if case == "replaced":
        task.file.write_bytes(task.file.read_bytes() + b" ")
    (task.root / "trace").write_bytes(output)
    sys.stdout.buffer.write(output)


def check(cli, case):
    with tempfile.TemporaryDirectory(dir="/private/tmp") as tmp:
        root = Path(tmp)
        source = root / "export"
        source.mkdir()
        (source / "file").write_text("fixture")
        launcher = root / "launch"
        launcher.write_text(
            "#!/bin/sh\nexec "
            + shlex.join(
                [sys.executable, "-IB", str(Path(__file__).resolve()), "launch", str(cli), case]
            )
            + ' "$1" 2>"$PWD/err"\n'
        )
        launcher.chmod(0o700)
        roles = ["deliver-code-reviewer"]
        if case in ("two-roles", "second-invalid"):
            roles.append("deliver-correctness-reviewer")
        marker = root / "launched"
        job = root / "job"
        p = subprocess.run(
            [
                ENGINE,
                "admit-review",
                job,
                source,
                "1",
                ",".join(roles),
                launcher,
                "--",
                "/bin/sh",
                "-ec",
                'cat > "$1"',
                "_",
                marker,
            ],
            capture_output=True,
            timeout=130,
        )
        result = json.loads(p.stdout if p.returncode == 0 else p.stderr)
        decision = result.get("reason", "accepted")
        traces = []
        for role in roles:
            trace = job / role / "trace"
            if not trace.exists():
                raise RuntimeError((case, result, (trace.parent / "err").read_text()[-500:]))
            events = [json.loads(line) for line in trace.read_bytes().splitlines()]
            hooks = [
                e
                for e in events
                if e.get("subtype") == "hook_response" and e.get("hook_event") == "SubagentStop"
            ]
            if (
                not any(e.get("subtype") == "task_notification" for e in events)
                or events[-1]["subtype"] != "success"
            ):
                raise RuntimeError("missing parent notification")
            traces.append([h["exit_code"] for h in hooks])
        print(case, decision, traces, marker.exists(), flush=True)
        expected = {
            "valid": [0],
            "corrected": [2, 0],
            "skipped": [],
            "exit-127": [127],
            "replaced": [0],
            "stale": [0],
            "objections": [0],
        }.get(case, [2, 0])
        sequences = {"two-roles": [[0], [0]], "second-invalid": [[0], [2, 0]]}.get(case, [expected])
        if traces != sequences:
            raise RuntimeError((case, traces))
        if decision != CASES[case] or marker.exists() != (decision == "accepted"):
            raise RuntimeError((case, result, hooks[-1:] if hooks else []))
        if marker.exists() and set(json.loads(marker.read_bytes())["reports"]) != set(roles):
            raise RuntimeError("incomplete reports")


if __name__ == "__main__":
    if sys.argv[1:2] == ["launch"]:
        launch(Path(sys.argv[4]), Path(sys.argv[2]), sys.argv[3])
    else:
        cli = Path(shutil.which("claude")).resolve()
        print(subprocess.check_output([cli, "--version"], text=True).strip(), flush=True)
        for case in sys.argv[1:] or CASES:
            check(cli, case)
