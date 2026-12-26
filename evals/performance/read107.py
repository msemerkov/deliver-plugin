"""Equivalent Python entry points for the read-only #106 commands."""
import sys
import json

sys.path.insert(0, sys.argv[1])
from deliver_engine import store, workspace

if sys.argv[2] != "checkout":
    s = store.load(store.STATE)
if sys.argv[2] == "state":
    answer = {k: s[k] for k in ("version", "mode", "flow_id", "revision", "step")}
elif sys.argv[2] in ("inspect", "checkout"):
    tree = workspace.inspect(s) if sys.argv[2] == "inspect" else workspace.checkout(".")
    files = tree["files"]
    answer = dict(snapshot=workspace.digest(files), count=len(files))
else:
    raise ValueError(sys.argv[2])
print(json.dumps(answer))
