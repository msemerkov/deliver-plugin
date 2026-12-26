"""Isolated macOS launcher for #122. Only a scripted local Messages endpoint is supported."""
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess

from admission122 import REPORT, parse, require

HERE = Path(__file__).resolve().parent


def unpack(root):
    name = "aarch64-apple-darwin"
    archive = HERE.parent / "results/121" / f"deliver-{name}.tar.gz"
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    require(digest == json.loads((HERE / "results121.json").read_text())[name]["sha256"], "kit")
    subprocess.run(["/usr/bin/tar", "-xzf", archive, "-C", root], check=True)
    return root / "deliver", digest


def launch(task, cli, plugin, port, fault=""):
    home = task.root / "profile"
    home.mkdir()
    tools = task.root / "tools"
    tools.mkdir()
    for name in "bash sh git jq dirname basename date stat sed cat cp mv ln mkdir mktemp rm true env uname pwd wc".split():
        (tools / name).symlink_to(shutil.which(name))
    bundle = task.root / "deliver"
    shutil.copytree(plugin, bundle, symlinks=True)
    # macOS Bash 3 creates here-string files outside the private profile.
    # Stream identical input to jq without granting shared temp write access.
    validator = bundle / "hooks/validate-review-json.sh"
    script = validator.read_text()
    require(script.count('<<<"$input"') == 3, "unexpected hook")
    validator.write_text(script.replace("$(jq -r", """$(printf '%s\\n' "$input" | jq -r""")
                         .replace('<<<"$input"', ''))
    observer = bundle / "hooks/observe122.py"
    shutil.copyfile(HERE / observer.name, observer)
    manifest = bundle / "hooks/hooks.json"
    data = json.loads(manifest.read_text())
    hook = data["hooks"]["SubagentStop"][0]["hooks"][0]
    command = hook["command"]
    if fault in ("missing-bash", "missing-jq", "missing-git"):
        limited = task.root / "limited"
        limited.mkdir()
        for tool in tools.iterdir():
            if tool.name != fault[8:]:
                (limited / tool.name).symlink_to(tool)
        command = "export PATH=" + shlex.quote(str(limited)) + "; " + command
    hook["command"] = shlex.join([str(bundle / "runtime/bin/python3.13"), "-IBS",
                                  str(observer), REPORT, command])
    if fault in ("exit-1", "exit-127"):
        hook["command"] = "exit " + fault[5:]
    if fault == "skipped":
        del data["hooks"]["SubagentStop"]
    for groups in data["hooks"].values():
        for group in groups:
            for item in group["hooks"]:
                item["command"] = "export TMPDIR=" + shlex.quote(str(home)) + "; " + item["command"]
    manifest.write_text(json.dumps(data))
    env = dict(HOME=str(home), TMPDIR=str(home), PATH=str(tools), CLAUDE_CONFIG_DIR=str(home / ".claude"),
               CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_AUTOUPDATER="1",
               GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file", ANTHROPIC_API_KEY="fixture",
               ANTHROPIC_BASE_URL=f"http://127.0.0.1:{port}")
    policy = f'''(version 1)(allow default)(deny network*)
        (allow network-outbound (remote ip "localhost:{int(port)}"))
        (deny file-read-data (subpath "/Users") (subpath (param "PRIVATE")))
        (allow file-read-data (literal (param "CLI")) (subpath (param "TASK")))
        (deny file-write*)(allow file-write* (subpath (param "HOME"))
            (subpath (param "REPORTS")) (literal "/dev/null"))'''
    params = dict(HOME=home, PRIVATE=task.root.parent, TASK=task.root, CLI=cli, REPORTS=task.file.parent)
    prefix = ["/usr/bin/sandbox-exec"]
    for k, v in params.items():
        prefix.extend(["-D", f"{k}={v}"])
    prefix.extend(["-p", policy])
    # Abort if the sandbox permits access to the private job or snapshot writes.
    probe = subprocess.run([*prefix, "/bin/sh", "-c",
        'if cat "$1" || /usr/bin/touch "$2" || /usr/bin/touch "$3"; then exit 1; fi; echo ok',
        "_", task.root.parent / "spent", task.repo / "candidate/probe", observer],
        cwd=task.repo, env=env, capture_output=True)
    require(probe.returncode == 0 and probe.stdout == b"ok\n", "isolation")
    prompt = f"Delegate one review to {task.role}. Return {task.message}. Fields {json.dumps(task.fields)}"
    proc = subprocess.Popen([*prefix, cli, "-p", prompt, "--session-id", task.session,
        "--plugin-dir", bundle, "--setting-sources", "", "--model", "sonnet",
        "--tools", "Agent,Write,Read", "--allowedTools", "Agent", "Write", "Read",
        "--output-format", "stream-json", "--verbose", "--include-hook-events"],
        env=env, cwd=task.repo, stdin=subprocess.DEVNULL, stdout=-1, stderr=-1, start_new_session=True)
    try:
        output, error = proc.communicate(timeout=50)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        raise
    if proc.returncode:
        raise RuntimeError((proc.returncode, error[-300:], output[-300:]))
    return [parse(line) for line in output.splitlines()]
