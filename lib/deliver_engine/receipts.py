"""Read the host's own user message, never a transcript supplied by the hook."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import pwd
import re

from .workspace import digest


def account_home():
    # Environment variables and the payload are both under the invoker's control.
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def _path(host, sid):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", sid):
        return None
    home = account_home()
    pattern = (f".codex/sessions/*/*/*/rollout-*-{sid}.jsonl" if host == "codex"
               else f".claude/projects/*/{sid}.jsonl")
    files = list(home.glob(pattern))
    if len(files) != 1:
        return None
    path = files[0]
    if path.resolve() != path or not path.is_file():
        return None
    st = path.stat()
    if st.st_uid != os.getuid() or st.st_mode & 0o022:
        return None
    return path


def _text(content, kind):
    if isinstance(content, str):
        return content
    if isinstance(content, list) and len(content) == 1 and content[0].get("type") == kind:
        return content[0].get("text", "")
    return ""


def message(s, sid, after, receipt=None):
    """Only the latest user turn may grant a decision. A recorded receipt can be rechecked later."""
    host = s["host"]
    if host not in ("codex", "claude"):
        return None
    try:
        path = _path(host, sid)
        if not path:
            return None
        roots = (s["main"], s["worktree"])
        start = datetime.fromisoformat(after.replace("Z", "+00:00"))
        bound = False
        found = None
        with path.open() as stream:
            for line in stream:
                if not line.endswith("\n"):
                    break
                row = json.loads(line)
                if host == "codex":
                    item = row.get("payload", {})
                    if row.get("type") == "session_meta":
                        bound = item.get("id") == sid and item.get("cwd") in roots
                        continue
                    if (not bound or row.get("type") != "response_item" or item.get("type") != "message"
                            or item.get("role") != "user"):
                        continue
                    text = _text(item["content"], "input_text")
                else:
                    if (row.get("type") != "user" or row.get("sessionId") != sid
                            or row.get("cwd") not in roots or row.get("isSidechain")
                            or row.get("isMeta") or row["message"].get("role") != "user"):
                        continue
                    text = _text(row["message"]["content"], "text")
                at = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
                if not start < at <= datetime.now(timezone.utc):
                    continue
                key = digest([host, sid, row["timestamp"], text])
                if receipt is not None and receipt != key:
                    continue
                found = (text.strip(), key)
        return found
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RuntimeError):
        return None
