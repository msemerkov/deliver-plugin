"""Local stdio tool. Fixed engine, directory and operation, no user arguments."""
import json
import os
from pathlib import Path
import subprocess
import sys

engine, work = sys.argv[1:]
for line in sys.stdin:
    obj = json.loads(line)
    if "id" not in obj:
        continue
    method = obj["method"]
    if method == "initialize":
        result = dict(protocolVersion=obj["params"]["protocolVersion"], capabilities=dict(tools={}),
                      serverInfo=dict(name="fixture", version="1"))
    elif method == "tools/list":
        result = dict(tools=[dict(name="resume", description="Resume the local test flow",
                                  inputSchema=dict(type="object", properties={}, additionalProperties=False))])
    elif method == "tools/call" and obj["params"]["name"] == "resume":
        root = Path(__file__).parent
        state = json.loads((Path(work) / ".agents/deliver/state.json").read_bytes())
        if state["step"] not in ("gate_b", "ci", "done") or state["config"].get("auto_publish"):
            raise ValueError("unexpected step or publication mode")
        env = dict(os.environ, PATH=f"{root}/tools:/usr/bin:/bin", GIT_ALLOW_PROTOCOL="file")
        proc = subprocess.run([engine, "resume"], cwd=work, env=env, text=True, capture_output=True, timeout=20)
        if proc.returncode:
            raise ValueError(proc.stderr[-200:])
        view = json.loads(proc.stdout)
        row = {k: view[k] for k in ("flow_id", "step", "revision")}
        with (root / "resumes").open("a") as out:
            print(json.dumps(row), file=out)
        result = dict(content=[dict(type="text", text=json.dumps(row))])
    else:
        result = {}
    print(json.dumps(dict(jsonrpc="2.0", id=obj["id"], result=result)), flush=True)
