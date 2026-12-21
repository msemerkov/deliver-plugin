"""One authoritative JSON document per worktree, including the event ledger."""
import contextlib
import datetime
import fcntl
import json
import os
import re
from pathlib import Path
import tempfile

from . import core, metrics
from .workspace import DATA, digest, git, identity

STATE = DATA / "state.json"
SHADOW = DATA / "shadow.json"


def atomic(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        try:
            json.dump(value, f, sort_keys=True, allow_nan=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
            fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            Path(f.name).unlink(missing_ok=True)


@contextlib.contextmanager
def lock():
    identity()
    DATA.mkdir(parents=True, exist_ok=True)
    with os.fdopen(os.open(DATA / "engine.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def validate(s):
    if s.get("version") != 2 or s.get("mode") not in ("enforce", "shadow"):
        raise ValueError("unsupported_state")
    if (s.get("forge") not in (None, "github", "gitlab") or
            not re.fullmatch(r"[a-f0-9]{40}([a-f0-9]{24})?", s["diff_base"]) or
            any(not re.fullmatch("[a-f0-9]{64}", s[k]) for k in ("snapshot", "spec_hash", "contract_hash"))):
        raise ValueError("invalid_binding")
    if ("pushed_sha" in s and not re.fullmatch(r"[a-f0-9]{40}([a-f0-9]{24})?", s["pushed_sha"])) or (
            "mr_id" in s and not re.fullmatch("[0-9]+", s["mr_id"])):
        raise ValueError("invalid_publication")
    seq = core.steps(s["route"], s["spec_order"])
    if s["class"] not in core.CLASSES[s["route"]] or s["step"] not in (
            seq + ["tests", "ci", "blocked", "done", "aborted"]):
        raise ValueError("incompatible_route")
    entries = s["journal"]
    if (not entries or s["revision"] != len(entries) - 1 or entries[-1]["next_step"] != s["step"]
            or len({e["event_id"] for e in entries}) != len(entries)
            or any(e["revision"] != i or (i and entries[i-1]["next_step"] != e["step"])
                   for i, e in enumerate(entries))):
        raise ValueError("invalid_journal")
    if s["step"] in ("ci", "done") and not (s.get("mr_id") and s.get("pushed_sha")):
        raise ValueError("missing_publication")
    if s["step"] == "publish" and s["gates"].get("gate_b") != "approved":
        raise ValueError("gate_b_required")


def load(path):
    identity()
    if path.is_symlink():
        raise ValueError("unsafe_state_file")
    s = json.loads(path.read_text())
    if not isinstance(s, dict) or s.get("version") != 2:
        raise ValueError("unsupported_state_use_migrate_for_v1")
    if s.pop("checksum", None) != digest(s):
        raise ValueError("state_checksum_mismatch")
    validate(s)
    if path != (SHADOW if s["mode"] == "shadow" else STATE):
        raise ValueError("wrong_mode")
    if any(s[k] != v for k, v in identity().items()):
        raise ValueError("wrong_worktree_or_branch")
    return s


def append(s, event_id, request, kind, prior, source, reason="ok"):
    s["revision"] = len(s["journal"])
    s["journal"].append(dict(
        event_id=event_id, request=request, type=kind, step=prior, next_step=s["step"],
        revision=s["revision"], source=source, outcome="accepted", reason=reason,
        at=datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")))


def progress(s):
    args = s["route"], s["spec_order"]
    seq = core.steps(*args)
    step = s["step"]
    if step == "tests" and step not in seq:
        step = "red"
    current = seq.index(step) + 1 if step in seq else len(seq)
    return dict(flow="deliver " + s["branch"], session_id=s["session_id"],
                steps=core.labels(*args), current=current, note=s.get("reason", s["step"]),
                done=s["step"] in core.TERMINAL, ci_status=s.get("ci_status"),
                pr_status=s.get("pr_status"), delivery_status=s.get("delivery_status"))


def persist(s):
    validate(s)
    path = SHADOW if s["mode"] == "shadow" else STATE
    atomic(path, dict(s, checksum=digest(s)))


def project(s):
    if s["mode"] == "enforce":
        atomic(DATA / "progress.json", progress(s))
    metrics.record(s, Path(git("rev-parse", "--git-common-dir")) / "deliver-metrics")
