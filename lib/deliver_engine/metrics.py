"""Private per-repository measurements. One atomic projection per flow."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import subprocess
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

HOSTS = {"codex", "claude", "antigravity", "kimi-code", "local", "test", "unknown"}
ROUTES = {"light", "spec", "prototype-first", "contract-first"}
GROUPS = ("version", "route", "host", "mode", "data_class")
CRITICAL = ("unapproved_publish", "false_ci_success", "duplicate_effect", "lost_edits")
LABELS = (*CRITICAL, "expected_match", "intervention", "defects", "missed", "clean",
          "false_objections", "tokens", "cost_usd", "recoveries", "attempts")


def utc(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def key(flow_id):
    return hashlib.sha256(flow_id.encode()).hexdigest()


def project(state):
    seen = set()
    events = []
    for event in state["journal"]:
        if event["event_id"] not in seen:
            events.append(event)
            seen.add(event["event_id"])
    # A late resume observes CI after it finished. Keep the actual observation
    # time in the journal but cap elapsed time at verified completion.
    cutoff = utc(events[-1]["at"])
    evidence = events[-1].get("evidence", {})
    if (state["step"] == "done" and events[-1].get("type") == "ci"
            and evidence.get("status") == "success" and evidence.get("completed_at")
            and evidence.get("sha") == state.get("pushed_sha")):
        finished = utc(evidence["completed_at"])
        published = next((utc(e["at"]) for e in reversed(events) if e["next_step"] == "ci"
                          and e.get("type") == "published"), None)
        if published and published <= finished <= cutoff:
            cutoff = finished
    seconds = 0.0
    for start, end in zip(events, events[1:]):
        if not start["next_step"].startswith("gate_") and start["next_step"] not in ("blocked", "done", "aborted"):
            seconds += max(0, (min(utc(end["at"]), cutoff) - utc(start["at"])).total_seconds())
    host = state.get("host")
    source = state.get("data_class")
    if source is None and host in {"test", "local"}:
        source = "fixture"
    step = state["step"]
    return dict(version=2, route=state["route"] if state["route"] in ROUTES else "unknown",
                host=host if host in HOSTS else "unknown",
                mode=state["mode"] if state["mode"] in ("enforce", "shadow") else "unknown",
                data_class=source if source in ("fixture", "eval", "live") else "unknown",
                status=step if step in ("blocked", "done", "aborted") else "open",
                started=utc(events[0]["at"]).isoformat(), updated=cutoff.isoformat(),
                revision=state["revision"], seconds=seconds)


def record(state, path):
    """Call under the flow lock, including on completion before worktree cleanup."""
    if not state.get("journal"):
        return
    path = Path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = path / (key(state["flow_id"]) + ".json")
    row = project(state)
    with tempfile.NamedTemporaryFile(mode="w", dir=path, delete=False) as f:
        try:
            json.dump(row, f, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, target)
        finally:
            Path(f.name).unlink(missing_ok=True)


def validate_labels(labels):
    if not isinstance(labels, dict) or set(labels) - set(LABELS):
        raise ValueError("unknown label")
    for name, value in labels.items():
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError("invalid label value")
        if name != "cost_usd" and type(value) is not int:
            raise ValueError("integer count required")
        if name in {"expected_match", "intervention"} and value > 1:
            raise ValueError("expected 0 or 1")
    for num, den in [("recoveries", "attempts"), ("missed", "defects"), ("false_objections", "clean")]:
        if (num in labels) != (den in labels) or labels.get(num, 0) > labels.get(den, 0):
            raise ValueError(f"invalid {num}/{den}")


def ratio(rows, num, den=None):
    observed = [r for r in rows if num in r]
    n = sum(r[den] for r in observed) if den else len(observed)
    count = sum(r[num] for r in observed)
    return dict(count=count, n=n, rate=count / n if n else None)


def distribution(rows, name):
    values = sorted(r[name] for r in rows if name in r)
    n = len(values)
    def percentile(p):
        return values[math.ceil(n * p) - 1] if n else None
    return dict(n=n, p50=percentile(.50), p95=percentile(.95),
                mean=sum(values) / n if n else None)


def summarize(rows, now):
    counts = Counter()
    for r in rows:
        status = r["status"]
        if status == "open" and (now - utc(r["updated"])).total_seconds() >= 43200:
            status = "stale"
        counts[status] += 1
    completed = [r for r in rows if r["status"] == "done"]
    return dict(n=len(rows), status=dict(counts),
                critical={k: dict(n=sum(k in r for r in rows),
                                  count=sum(r.get(k, 0) for r in rows)) for k in CRITICAL},
                recovery=ratio(rows, "recoveries", "attempts"), correctness=ratio(rows, "expected_match"),
                intervention=ratio(completed, "intervention"), missed=ratio(rows, "missed", "defects"),
                false_objections=ratio(rows, "false_objections", "clean"),
                **{k: distribution(completed, k) for k in ("seconds", "tokens", "cost_usd")})


def report(path, labels=None, since=None, until=None, now=None):
    now = now or datetime.now(timezone.utc)
    grouped = defaultdict(list)
    for f in path.glob("*.json"):
        row = json.loads(f.read_text())
        start = utc(row["started"])
        if (since and start < since) or (until and start >= until):
            continue
        extra = (labels or {}).get(f.stem, {})
        validate_labels(extra)
        grouped[tuple(row[k] for k in GROUPS)].append({**row, **extra})
    return [dict(zip(GROUPS, group), **summarize(rows, now))
            for group, rows in sorted(grouped.items())]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since", type=utc)
    parser.add_argument("--until", type=utc)
    parser.add_argument("--labels", type=Path, help="Local annotations keyed by SHA256(flow_id)")
    args = parser.parse_args()
    common = subprocess.check_output(["git", "rev-parse", "--git-common-dir"], text=True).strip()
    labels = json.loads(args.labels.read_text()) if args.labels else {}
    groups = report(Path(common) / "deliver-metrics", labels, args.since, args.until)
    print(json.dumps({"groups": groups, "status": "ok" if groups else "нет данных"}, indent=2, ensure_ascii=False))
