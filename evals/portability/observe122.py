"""Bind the #121 hook result to the file and event in Claude's CLI hook_response."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys


def digest(path):
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as f:
            if stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                data = f.read(1024 * 1024 + 1)
                if len(data) <= 1024 * 1024:
                    return hashlib.sha256(data).hexdigest()
    except OSError:
        pass
    return None


def main():
    raw = sys.stdin.buffer.read()
    event = json.loads(raw)
    path, command = sys.argv[1:]
    if event["hook_event_name"] != "SubagentStop" or Path(event["cwd"]) != Path.cwd():
        return 1
    before = digest(path)
    result = subprocess.run(["/bin/sh", "-c", command], input=raw, capture_output=True, timeout=8)
    meta = dict(session=event["session_id"], agent=event["agent_id"], role=event["agent_type"],
                active=event["stop_hook_active"], message=event["last_assistant_message"],
                digest=before if before == digest(path) else None)
    if result.returncode == 2:
        meta["feedback"] = result.stderr.decode(errors="replace")[-512:]
    print(json.dumps(meta), file=sys.stderr)
    sys.stdout.buffer.write(result.stdout)
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
