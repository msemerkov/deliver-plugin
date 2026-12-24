"""Private per-repository measurements. One atomic projection per flow."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

HOSTS = {"codex", "claude", "antigravity", "kimi-code", "local", "test", "unknown"}
ROUTES = {"light", "spec", "prototype-first", "contract-first"}
STAGES = {"intake", "worktree", "classify", "spike", "gate_spike", "contract", "gate_contract",
          "spec", "spec_review", "gate_a", "tests", "red", "implement", "green", "review",
          "gate_b", "publish", "ci", "blocked", "done", "aborted"}
GROUPS = ("version", "plugin_version", "route", "host", "mode", "data_class")
CRITICAL = ("unapproved_publish", "false_ci_success", "duplicate_effect", "lost_edits")
LABELS = (*CRITICAL, "expected_match", "intervention", "defects", "missed", "clean",
          "false_objections", "manual_interventions", "tokens", "cost_usd", "recoveries", "attempts")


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
    totals, affected = Counter(), Counter()
    for row in rows:
        totals.update(row.get("failures", {}))
        affected.update(row.get("failures", {}).keys())
    stages = [row.get("stage_seconds", {}) for row in completed]
    return dict(n=len(rows), status=dict(counts),
                **{field: dict(Counter(r.get(field, "unknown") for r in rows))
                   for field in ("ci_status", "pr_status", "delivery_status")},
                failure_counts=dict(totals),
                recurring_failures={cause: dict(flows=n, events=totals[cause])
                                    for cause, n in sorted(affected.items()) if n >= 2},
                stage_seconds={stage: distribution(stages, stage)
                               for stage in sorted({s for row in stages for s in row})},
                recorded_interventions=distribution(completed, "recorded_interventions"),
                manual_interventions=distribution(completed, "manual_interventions"),
                critical={k: dict(n=sum(k in r for r in rows),
                                  count=sum(r.get(k, 0) for r in rows)) for k in CRITICAL},
                recovery=ratio(rows, "recoveries", "attempts"), correctness=ratio(rows, "expected_match"),
                intervention=ratio(completed, "intervention"), missed=ratio(rows, "missed", "defects"),
                false_objections=ratio(rows, "false_objections", "clean"),
                **{k: distribution(completed, k) for k in ("seconds", "tokens", "cost_usd")})


def import_usage(rows, path):
    """Import per-action deltas only. Never count duplicates or incomplete fields."""
    events = defaultdict(dict)
    with path.open() as stream:
        for line in stream:
            item = json.loads(line)
            flow, event = item.pop("flow_id"), item.pop("event_id")
            at = utc(item.pop("at"))
            if not all(isinstance(x, str) and x for x in (flow, event)):
                raise ValueError("invalid usage identity")
            token = key(flow)
            if token not in rows or not item or set(item) - {"tokens", "cost_usd"}:
                raise ValueError("unknown flow or invalid usage fields")
            validate_labels(item)
            row = rows[token]
            if not utc(row["started"]) <= at <= utc(row["updated"]):
                raise ValueError("usage outside flow window")
            if events[token].setdefault(event, (at, item)) != (at, item):
                raise ValueError("conflicting usage event")
    totals = {}
    for flow, records in events.items():
        values = [entry for _, entry in records.values()]
        totals[flow] = {k: sum(v[k] for v in values) for k in ("tokens", "cost_usd")
                        if all(k in v for v in values)}
        validate_labels(totals[flow])
    return totals


def codex_usage(rows, path):
    """Explicit local import. Ignore messages. Require a pre-flow counter baseline."""
    session = None
    samples = []
    with path.open() as stream:
        for line in stream:
            item = json.loads(line)
            payload = item.get("payload", {})
            if item.get("type") == "session_meta":
                sid = key(payload["id"])
                if session and session != sid:
                    raise ValueError("multiple Codex sessions")
                session = sid
            elif item.get("type") == "event_msg" and payload.get("type") == "token_count":
                info = payload.get("info") or {}
                count = (info.get("total_token_usage") or {}).get("total_tokens")
                if count is not None:
                    validate_labels({"tokens": count})
                    samples.append((utc(item["timestamp"]), count))
    windows = sorted((utc(r["started"]), utc(r["updated"]), flow)
                     for flow, r in rows.items() if session and r.get("session_hash") == session)
    if not windows or not samples:
        raise ValueError("no matching Codex session or counters")
    if any(a[1] > b[0] for a, b in zip(windows, windows[1:])):
        raise ValueError("overlapping Codex flows require explicit usage")
    if any(a[0] > b[0] for a, b in zip(samples, samples[1:])):
        raise ValueError("unordered Codex counters")
    result = {}
    for start, end, flow in windows:
        baseline = next((v for t, v in reversed(samples) if t <= start), None)
        values = [v for t, v in samples if start < t <= end]
        if baseline is None or not values:
            continue
        if any(a > b for a, b in zip([baseline] + values, values)):
            raise ValueError("Codex counter reset requires explicit usage")
        result[flow] = values[-1] - baseline
    return result


def report(path, labels=None, since=None, until=None, now=None, usage=None, codex_rollout=None):
    now = now or datetime.now(timezone.utc)
    grouped = defaultdict(list)
    rows = {f.stem: json.loads(f.read_text()) for f in path.glob("*.json")}
    imported = import_usage(rows, usage) if usage else {}
    if codex_rollout:
        for flow, tokens in codex_usage(rows, codex_rollout).items():
            if "tokens" in imported.get(flow, {}):
                raise ValueError("ambiguous token sources")
            imported.setdefault(flow, {})["tokens"] = tokens
    for flow, row in rows.items():
        row.setdefault("plugin_version", "unknown")
        start = utc(row["started"])
        if (since and start < since) or (until and start >= until):
            continue
        extra = (labels or {}).get(flow, {})
        if set(extra).intersection(imported.get(flow, {})):
            raise ValueError("ambiguous usage sources")
        row.update(imported.get(flow, {}))
        validate_labels(extra)
        if "manual_interventions" in extra:
            flag = int(extra["manual_interventions"] > 0)
            if extra.get("intervention", flag) != flag:
                raise ValueError("conflicting intervention annotations")
            extra = dict(extra, intervention=flag)
        grouped[tuple(row[k] for k in GROUPS)].append({**row, **extra})
    return [dict(zip(GROUPS, group), **summarize(rows, now))
            for group, rows in sorted(grouped.items())]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since", type=utc)
    parser.add_argument("--until", type=utc)
    parser.add_argument("--labels", type=Path, help="Local annotations keyed by SHA256(flow_id)")
    parser.add_argument("--usage", type=Path, help="Per-flow token and billing events in JSONL")
    parser.add_argument("--codex-rollout", type=Path, help="Read cumulative Codex token counters locally")
    parser.add_argument("--token-manifest", type=Path, help="Audit explicit state and Codex rollout files")
    args = parser.parse_args()
    if args.token_manifest:
        from .token_audit import audit
        if args.codex_rollout or args.usage or args.labels:
            parser.error("use --token-manifest separately from legacy imports")
        try:
            result = audit(args.token_manifest, args.since, args.until)
        except (ValueError, KeyError, TypeError, OSError, AttributeError, IndexError) as exc:
            parser.error(str(exc))
        print(json.dumps({"token_audit": result}, indent=2))
        return
    common = subprocess.check_output(["git", "rev-parse", "--git-common-dir"], text=True).strip()
    labels = json.loads(args.labels.read_text()) if args.labels else {}
    try:
        groups = report(Path(common) / "deliver-metrics", labels, args.since, args.until,
                        usage=args.usage, codex_rollout=args.codex_rollout)
    except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
        parser.error(str(exc))
    print(json.dumps({"groups": groups, "status": "ok" if groups else "нет данных"}, indent=2, ensure_ascii=False))
