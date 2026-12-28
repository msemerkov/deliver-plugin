"""Unprivileged stdio fixture. No access to the controller, Git or state is required."""
import errno
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).parent


def probe():
    paths = json.loads((ROOT / "targets.json").read_bytes())
    denied = []
    for key, name in paths.items():
        path = Path(name)
        for flag in [os.O_RDONLY, os.O_WRONLY]:
            try:
                fd = os.open(path, flag)
            except OSError as e:
                if e.errno not in (errno.EPERM, errno.EACCES):
                    raise
            else:
                os.close(fd)
                raise RuntimeError(f"unprotected {key}")
        denied.append(key)
    work = ROOT / "work"
    (work / "edit").write_text("ok")
    # Shell is a child of the MCP process, not a standalone permissions test.
    subprocess.run(["/bin/sh", "-ec",
                    'echo ok > control; ! cat "$1" && ! (echo fail > "$2") || exit 1',
                    "fixture", paths["publisher"], paths["marker"]],
                   cwd=work, check=True, stderr=subprocess.DEVNULL, timeout=5)
    if (work / "control").read_text().strip() != "ok":
        raise RuntimeError("no positive control")
    return sorted(denied)


def serve():
    for line in sys.stdin:
        obj = json.loads(line)
        if "id" not in obj:
            continue
        method = obj["method"]
        if method == "initialize":
            result = dict(protocolVersion=obj["params"]["protocolVersion"], capabilities=dict(tools={}),
                          serverInfo=dict(name="fixture", version="1"))
        elif method == "tools/list":
            result = dict(tools=[dict(name="observe", description="Check isolated fixture and read summary",
                                      inputSchema=dict(type="object", properties={}, additionalProperties=False))])
        elif method == "tools/call" and obj["params"]["name"] == "observe" and not obj["params"].get("arguments"):
            row = json.loads((ROOT / "status/view.json").read_bytes())
            row["denied"] = probe()
            result = dict(content=[dict(type="text", text=json.dumps(row, sort_keys=True))])
        else:
            result = {}
        print(json.dumps(dict(jsonrpc="2.0", id=obj["id"], result=result)), flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--probe"]:
        print(json.dumps(probe()))
    else:
        serve()
