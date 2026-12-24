"""Private per-repository measurements. One atomic projection per flow."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .atomic import replace

HOSTS = {"codex", "claude", "antigravity", "kimi-code", "local", "test", "unknown"}
ROUTES = {"light", "spec", "prototype-first", "contract-first"}
STAGES = {"intake", "worktree", "classify", "spike", "gate_spike", "contract", "gate_contract",
          "spec", "spec_review", "gate_a", "tests", "red", "implement", "green", "review",
          "gate_b", "publish", "ci", "blocked", "done", "aborted"}


def utc(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def key(flow_id):
    return hashlib.sha256(flow_id.encode()).hexdigest()


def _evidence(event):
    value = event.get("evidence")
    return value if isinstance(value, dict) else {}


def _completion(value):
    # The optional forge timestamp must contain both a date and a time.
    if not isinstance(value, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}"
            r"(?:\.[0-9]+)?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])?", value):
        return None
    try:
        return utc(value)
    except (ValueError, OverflowError):
        return None


def failure(event):
    """Allowlist categories only. Never project arbitrary reasons or command output."""
    evidence = _evidence(event)
    if event.get("type") in ("ci", "sync_ci") and evidence.get("status") == "failed":
        kind = evidence.get("failure_kind")
        return "ci_" + (kind if kind in ("infrastructure", "code", "flaky") else "unknown")
    if event.get("reason") in ("objections", "check_failed", "green_loop_limit",
                               "spec_review_limit", "code_review_limit", "pipeline_failed"):
        return event["reason"]
    return None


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
    evidence = _evidence(events[-1])
    pushed_sha = state.get("pushed_sha")
    if (state["step"] == "done" and events[-1].get("type") in ("ci", "sync_ci")
            and evidence.get("status") == "success"
            and isinstance(pushed_sha, str) and pushed_sha.strip()
            and evidence.get("sha") == pushed_sha):
        finished = _completion(evidence.get("completed_at"))
        published = next((utc(e["at"]) for e in reversed(events) if e["next_step"] == "ci"
                          and e.get("type") == "published"), None)
        if finished is not None and published and published <= finished <= cutoff:
            cutoff = finished
    failures = Counter(filter(None, map(failure, events)))
    interventions = sum(1 for event in events
                        if (event.get("type") == "published" and event.get("source") == "operator")
                        or _evidence(event).get("intervention") is True)
    durations = Counter()
    seconds = 0.0
    for start, end in zip(events, events[1:]):
        elapsed = max(0, (min(utc(end["at"]), cutoff) - utc(start["at"])).total_seconds())
        stage = start["next_step"]
        durations[stage if stage in STAGES else "unknown"] += elapsed
        if not stage.startswith("gate_") and stage not in ("blocked", "done", "aborted"):
            seconds += elapsed
    host = state.get("host")
    source = state.get("data_class")
    if source is None and host in {"test", "local"}:
        source = "fixture"
    step = state["step"]
    version = state.get("plugin_version", "unknown")
    if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
        version = "unknown"
    sid = state.get("session_id")
    return dict(version=2, plugin_version=version, stage_seconds=dict(durations),
                failures=dict(failures), recorded_interventions=interventions,
                session_hash=key(sid) if host == "codex" and sid and not state.get("session_changed") else None,
                route=state["route"] if state["route"] in ROUTES else "unknown",
                host=host if host in HOSTS else "unknown",
                mode=state["mode"] if state["mode"] in ("enforce", "shadow") else "unknown",
                data_class=source if source in ("fixture", "eval", "live") else "unknown",
                ci_status=state.get("ci_status", "unknown"),
                pr_status=state.get("pr_status", "unknown"),
                delivery_status=state.get("delivery_status", "unknown"),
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
    replace(target, json.dumps(row, allow_nan=False), sync_directory=False)
