"""Optional, bounded hooks/list probe for the portable doctor."""
import json
import os
from pathlib import Path
import selectors
import subprocess
import time

from . import decisions


def _hooks(cli):
    requests = [
        ("initialize", {"clientInfo": {"name": "deliver-doctor", "version": "1"},
                        "capabilities": {"experimentalApi": True}}),
        ("hooks/list", {"cwds": [str(Path.cwd())]}),
    ]
    deadline = time.monotonic() + 8
    remaining = 4 * 1024 * 1024
    with subprocess.Popen([cli, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc, selectors.DefaultSelector() as selector:
        try:
            selector.register(proc.stdout, selectors.EVENT_READ)
            pending = b""
            for index, (method, params) in enumerate(requests):
                msg = dict(id=index, method=method, params=params)
                proc.stdin.write((json.dumps(msg) + "\n").encode())
                proc.stdin.flush()
                while True:
                    while b"\n" not in pending:
                        timeout = deadline - time.monotonic()
                        if timeout <= 0 or not remaining or not selector.select(timeout):
                            raise ValueError("probe limit")
                        chunk = os.read(proc.stdout.fileno(), min(65536, remaining))
                        if not chunk:
                            raise ValueError("probe ended")
                        pending += chunk
                        remaining -= len(chunk)
                    line, pending = pending.split(b"\n", 1)
                    response = json.loads(line)
                    if response.get("id") == index and "method" not in response:
                        result = response["result"]
                        break
            entry, = result["data"]
            if entry.get("errors") or Path(entry["cwd"]) != Path.cwd():
                raise ValueError("invalid scope")
            return entry["hooks"]
        finally:
            proc.kill()


def diagnose(registered):
    if not registered:
        return dict(status="not_registered", hint="Check the opt-in chat hook installation.")
    cli = os.getenv("DELIVER_CODEX_CLI")
    if not cli or not Path(cli).is_absolute():
        return dict(status="unknown", hint="Set DELIVER_CODEX_CLI to the absolute path of a trusted Codex CLI.")
    try:
        hook, = [h for h in _hooks(cli) if h["eventName"] == "userPromptSubmit"
                 and h.get("command") == decisions.codex_command()
                 and Path(h["sourcePath"]) == decisions.codex_config().resolve()]
        status = hook["trustStatus"] if hook["enabled"] is True else "disabled"
        if status in ("trusted", "untrusted", "modified", "disabled"):
            return dict(status=status, hint="" if status == "trusted" else
                        "Review the Deliver command and permissions in Codex /hooks before chat approvals.")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        pass
    return dict(status="unknown", hint="Could not verify the exact command. Check Codex /hooks.")
