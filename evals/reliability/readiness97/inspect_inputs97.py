"""One disposable reader with no imports from the controller or reference implementation."""
import hashlib
import json
import os
import sys


def digest(data):
    return hashlib.sha256(data).hexdigest()


raw = sys.stdin.buffer.read()
job = json.loads(raw)
if set(job) != {"request","files"} or os.listdir(".") or os.getenv("HOME"):
    raise ValueError("unexpected context")
files = {name:digest(body.encode()) for name,body in job["files"].items()}
print(json.dumps(dict(packet=digest(raw),files=files)))
