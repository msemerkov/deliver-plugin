"""Local, best-effort delivery, independent of the workflow transaction."""
from datetime import datetime, timezone
from pathlib import Path
import subprocess

from . import core
from .workspace import DATA, ROOT, digest


def emit(root, flow, revision, branch, event):
    marker = root / DATA / ("notice-" + digest([flow, revision, event]))
    if marker.parent.resolve() != marker.parent:
        return False
    try:
        # Atomic claim also deduplicates concurrent watchdog scans.
        with marker.open("x"):
            pass
    except OSError:
        return False
    try:
        subprocess.run(["bash", str(ROOT / "bin/notify-gate.sh"), event, branch[:80]],
                       timeout=5, capture_output=True, check=True, stdin=subprocess.DEVNULL)
        return True
    except (OSError, subprocess.SubprocessError):
        try:
            marker.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def notify(s, error=False):
    if (s["mode"] != "enforce" or s.get("data_class") != "live"
            or s["config"].get("notifications") is False):
        return
    row = s["journal"][-1]
    if error:
        event = "engine-error"
    elif s["step"] == "done":
        event = "completed"
    elif s["step"] == "blocked" or row["reason"] in ("failed", "check_failed", "manual"):
        if (len(s["journal"]) > 1 and row["step"] == "ci"
                and s["journal"][-2]["reason"] == row["reason"]):
            return
        event = "engine-error"
    else:
        return
    emit(Path.cwd(), s["flow_id"], s["revision"], s["branch"], event)


def notify_stall(s, revision):
    if (s["mode"] == "enforce" and s.get("data_class") == "live"
            and s["config"].get("notifications") is not False):
        emit(Path.cwd(), s["flow_id"], revision, s["branch"], "stalled")


def scan(minutes):
    if minutes < 1:
        raise ValueError("invalid_stall_threshold")
    from . import diagnostics, measurement
    summary = diagnostics.status_all()
    stalled = []
    for row in summary["flows"]:
        if row.get("version") != 2 or row["step"] in (*core.GATES, "blocked"):
            continue
        if row.get("notifications") is False or row.get("data_class") != "live":
            continue
        age = (datetime.now(timezone.utc) - measurement.utc(row["updated"])).total_seconds()
        if age >= minutes * 60:
            sent = emit(Path(row["worktree"]), row["flow_id"], row["revision"], row["branch"], "stalled")
            stalled.append(dict(branch=row["branch"], minutes=int(age // 60), emitted=sent))
    return dict(stalled=stalled, errors=summary["errors"])
