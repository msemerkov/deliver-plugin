"""Disposable stdio tool for the Codex UserPromptSubmit test. Only exposes the current binding."""

import json, sys, subprocess

for line in sys.stdin:
    obj = json.loads(line)
    if "id" not in obj:
        continue
    method = obj["method"]
    if method == "initialize":
        result = dict(
            protocolVersion=obj["params"]["protocolVersion"],
            capabilities=dict(tools={}),
            serverInfo=dict(name="fixture", version="1"),
        )
    elif method == "tools/list":
        result = dict(
            tools=[
                dict(
                    name="view",
                    annotations=dict(readOnlyHint=True, destructiveHint=False, openWorldHint=False),
                    description="Read current gate",
                    inputSchema=dict(type="object", properties={}),
                )
            ]
        )
    elif method == "tools/call":
        view = json.loads(subprocess.check_output([sys.argv[1], "next"], cwd=sys.argv[2]))
        result = dict(
            content=[dict(type="text", text=json.dumps(dict(chat_binding=view["chat_binding"])))]
        )
    else:
        result = {}
    print(json.dumps(dict(jsonrpc="2.0", id=obj["id"], result=result)), flush=True)
