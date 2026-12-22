"""Reconcile published flows across one repository, without rebinding sessions."""
import fcntl
import json
import os
from pathlib import Path
import subprocess

from . import alerts, publish, recovery, store
from .workspace import DATA, git


def reconcile_all(dry_run=False):
    return _scan(dry_run, notify=False)


def detect():
    """Watchdog scan. Only notification markers may be written."""
    return _scan(dry_run=True, notify=True)


def _scan(dry_run, notify):
    start = Path.cwd()
    common = Path(git("rev-parse", "--git-common-dir")).resolve()
    entries = git("worktree", "list", "--porcelain", "-z").split("\0")
    roots = [Path(field[9:]) for field in entries if field.startswith("worktree ")]
    flows, errors = [], []
    # Git lists the main checkout first. A flow belongs to a linked tree only.
    for root in roots[1:]:
        reason = "invalid_worktree"
        try:
            path = root / store.STATE
            if path.resolve() != path:
                raise ValueError("unsafe_state_path")
            if not path.is_file():
                continue
            os.chdir(root)
            if Path(git("rev-parse", "--git-common-dir")).resolve() != common:
                raise ValueError("wrong_repository")
            reason = "invalid_state"
            if json.loads(store.STATE.read_text()).get("version") == 1:
                continue
            # Same inode as store.lock(). Do not create a file during inspection
            # or let an active publisher prevent checking the remaining trees.
            lock = DATA / "engine.lock"
            reason = "missing_or_unsafe_lock"
            if not lock.is_file():
                raise ValueError("missing_lock")
            with os.fdopen(os.open(lock, os.O_RDONLY | os.O_NOFOLLOW), "rb") as handle:
                reason = "busy"
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                reason = "invalid_state"
                state = store.load(store.STATE)
                if (state["mode"] != "enforce" or not publish.supports(state, "reconcile")
                        or state["step"] in ("aborted", "publish") or state.get("legacy_step")
                        or state.get("publication", {}).get("intent")
                        or not (state.get("mr_id") and state.get("pushed_sha"))):
                    continue
                revision = state["revision"]
                reason = "reconciliation_failed"
                result = dict(recovery.sync(state, dry_run=dry_run, probe_only=notify), worktree=str(root))
                if notify and result["discrepancy"]:
                    enabled = state.get("data_class") == "live" and state["config"].get("notifications") is not False
                    result["emitted"] = enabled and alerts.emit(
                        root, state["flow_id"], revision, state["branch"], "drift")
                flows.append(result)
        except (ValueError, KeyError, TypeError, OSError, AttributeError, IndexError,
                RuntimeError, subprocess.SubprocessError):
            # Neither forge diagnostics nor malformed state should leak into a report.
            errors.append(dict(worktree=str(root), reason=reason))
        finally:
            os.chdir(start)
    return dict(dry_run=dry_run, flows=flows, errors=errors)
