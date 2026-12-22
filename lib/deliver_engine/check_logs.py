"""Append-only local check attempts. The caller holds the workflow lock."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re

from . import core
from .workspace import DATA, safe


def _folder(state):
    flow = state["flow_id"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", flow):
        raise ValueError("invalid_flow_id")
    return safe(str(DATA / "checks" / flow))


def attempt(state):
    parent = _folder(state) / str(state["revision"])
    safe(str(parent)).mkdir(mode=0o700, parents=True, exist_ok=True)
    number = 1 + max((int(p.name) for p in parent.iterdir() if p.name.isdecimal()), default=0)
    path = parent / str(number)
    path.mkdir(mode=0o700)
    return path


@contextmanager
def capture(state, kind):
    if kind not in ("red", "green"):
        yield None
        return
    folder = attempt(state)
    try:
        yield folder
    except Exception as exc:
        # Keep post-command refusals (e.g. drift) separate from the command result.
        reason = str(exc).split(":", 1)[0] if isinstance(exc, ValueError) else type(exc).__name__
        with safe(str(folder / "rejected.json")).open("x") as stream:
            json.dump(dict(step=kind, reason=reason), stream)
        raise


def record(folder, key, output, code, reason, **fields):
    log = safe(str(folder / (key + ".log")))
    with log.open("xb") as stream:
        stream.write(output)
    result = dict(log=str(log), exit=code, sha256=hashlib.sha256(output).hexdigest(),
                  reason=reason, **fields)
    with log.with_suffix(".json").open("x") as stream:
        json.dump(result, stream, sort_keys=True)
    return result


def prune(state, now=None):
    """Only prune this worktree's terminal flow after its retention window."""
    if state["step"] not in core.TERMINAL:
        return {"removed": 0, "reason": "active_flow"}
    end = datetime.fromisoformat(state["journal"][-1]["at"].replace("Z", "+00:00"))
    if (now or datetime.now(timezone.utc)) < end + timedelta(days=30):
        return {"removed": 0, "reason": "retention_window"}
    root = _folder(state)
    removed = 0
    if root.is_dir():
        for revision in root.iterdir():
            if not revision.name.isdecimal() or revision.is_symlink() or not revision.is_dir():
                continue
            for folder in revision.iterdir():
                if not folder.name.isdecimal() or folder.is_symlink() or not folder.is_dir():
                    continue
                for item in folder.iterdir():
                    owned = item.name == "rejected.json" or re.fullmatch(
                        r"(build|test|coverage|recheck)\.(log|json|report)", item.name)
                    if owned and not item.is_symlink() and item.is_file():
                        item.unlink()
                        removed += 1
    return {"removed": removed}
