"""Append-only local check attempts. The caller holds the workflow lock."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re

from . import core, local_checks
from .workspace import DATA, fingerprint, safe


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


class Rejected(ValueError):
    """Carry the exact attempt across lock release without a second state read."""
    def __init__(self, error, step, revision, folder):
        super().__init__(str(error))
        self.reason = str(error).partition(":")[0]
        self.step, self.revision, self.attempt = step, revision, int(folder.name)
        self.red_exit = _red_exit(folder, self.reason)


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
        if isinstance(exc, ValueError):
            raise Rejected(exc, kind, state["revision"], folder) from exc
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


def valid_artifacts(record):
    try:
        for path, key in (("log", "sha256"), ("report", "report_sha256")):
            if path == "report" and not (record.get(path) or record.get(key)):
                continue
            actual = fingerprint(safe(record[path]))
            if not actual or actual.split(":")[-1] != record[key]:
                return False
    except (OSError, KeyError, ValueError, RuntimeError):
        return False
    return True


def prune(state, now=None):
    """Only prune this worktree's terminal flow after its retention window."""
    if state["step"] not in core.TERMINAL:
        return {"removed": 0, "reason": "active_flow"}
    end = datetime.fromisoformat(state["journal"][-1]["at"].replace("Z", "+00:00"))
    if (now or datetime.now(timezone.utc)) < end + timedelta(days=30):
        return {"removed": 0, "reason": "retention_window"}
    root = _folder(state)
    names = {row["id"] for row in state.get("local_checks", [])}
    names.update((*local_checks.LEGACY, "recheck"))
    removed = 0
    if root.is_dir():
        for revision in root.iterdir():
            if not revision.name.isdecimal() or revision.is_symlink() or not revision.is_dir():
                continue
            for folder in revision.iterdir():
                if not folder.name.isdecimal() or folder.is_symlink() or not folder.is_dir():
                    continue
                for item in folder.iterdir():
                    owned = item.name == "rejected.json" or (
                        item.stem in names and item.suffix in (".log", ".json", ".report"))
                    if owned and not item.is_symlink() and item.is_file():
                        item.unlink()
                        removed += 1
    return {"removed": removed}


def _numbered(parent):
    return sorted((p for p in parent.iterdir() if p.name.isdecimal() and len(p.name) <= 16
                   and not p.is_symlink() and p.is_dir()), key=lambda p: int(p.name))


def _metadata(path):
    try:
        if not path.is_symlink() and path.is_file() and path.stat().st_size <= 65536:
            doc = json.loads(path.read_text())
            if isinstance(doc, dict):
                return doc
    except (ValueError, OSError, RecursionError):
        pass
    return {}


def _red_exit(folder, reason):
    if reason == "expected_failure_missing":
        for key in ("test", "recheck"):
            doc = _metadata(folder / (key + ".json"))
            if doc.get("reason") == reason and type(doc.get("exit")) is int:
                return doc["exit"]


def latest_rejection(state):
    """Ignore incomplete, superseded or malformed attempts. Never follow links."""
    try:
        parent = safe(str(_folder(state) / str(state["revision"])))
        folders = _numbered(parent)
        if folders:
            latest = folders[-1]
            doc = _metadata(latest / "rejected.json")
            if doc.get("step") == state["step"] and isinstance(doc.get("reason"), str):
                return dict(attempt=int(latest.name), reason=doc["reason"],
                            red_exit=_red_exit(latest, doc["reason"]))
    except (OSError, ValueError, RuntimeError):
        return None


def history(state):
    """Use the journal for accepted results. Sidecars only describe unaccepted tries."""
    root = _folder(state)
    if not root.is_dir():
        return
    names = {item["id"] for item in local_checks.confirmed(state)} | {"recheck"}
    accepted = {record.get("log"): record for row in state["journal"]
                for record in row.get("evidence", {}).get("checks", {}).values()}
    reasons = {"command_start_failed", "command_timeout", "command_failed", "expected_failure",
               "expected_failure_missing", "target_not_passed", "passed", "skipped"}
    for revision in _numbered(root):
        for folder in _numbered(revision):
            records = {}
            linked = False
            for key in sorted(names):
                doc = accepted.get(str(folder / (key + ".log")))
                if doc:
                    linked = True
                else:
                    doc = _metadata(folder / (key + ".json"))
                if doc:
                    reason = doc.get("reason")
                    code = doc.get("exit")
                    records[key] = dict(exit=code if type(code) is int else None,
                                        reason=reason if isinstance(reason, str) and reason in reasons else "unknown")
            yield dict(revision=int(revision.name), attempt=int(folder.name), accepted=linked,
                       rejected=(folder / "rejected.json").is_file(), checks=records)
