"""Admission at flow boundaries. The journal and gate revision stay untouched."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
import math

from . import core, measurement
from .workspace import DATA, digest, safe

METERS = {"tokens", "cost_usd"}
FIELDS = METERS | {"seconds", "review_cycles"}


def validate(limits):
    if not isinstance(limits, dict) or not limits or limits.keys() - FIELDS:
        raise ValueError("invalid_task_budget")
    for key, value in limits.items():
        if not (type(value) is int or (key == "cost_usd" and type(value) is float
                                      and math.isfinite(value))) or value <= 0:
            raise ValueError("invalid_task_budget")
    return limits


def limits_for(s):
    limits = s["config"]["task_budget"]
    for change in s.get("budget_extensions", []):
        limits = {**limits, **change["increase_to"]}
    return limits


def extend(s, changes, confirm):
    limits = limits_for(s)
    if any(k not in limits or v <= limits[k] for k, v in validate(changes).items()):
        raise ValueError("invalid_budget_increase")
    confirm(s, "extend-budget " + json.dumps(changes, sort_keys=True, separators=(",", ":")))
    s.setdefault("budget_extensions", []).append(dict(
        revision=s["revision"], at=datetime.now(timezone.utc).isoformat(), increase_to=changes))


def bind(s):
    if METERS.intersection(s["config"].get("task_budget", {})) and s["session_id"]:
        sessions = s.setdefault("budget_sessions", [])
        key = measurement.key(s["session_id"])
        if key not in sessions:
            sessions.append(key)


class UsageError(ValueError):
    """A public reason code with no host paths or IDs."""


def _sample(s, start, now):
    from decimal import Decimal
    from . import token_audit
    from . import decisions
    session = decisions.session(s["host"])
    if session and session != s["session_id"]:
        raise UsageError("resume_required")
    path = safe(str(DATA / "budget-usage.json"))
    doc = json.loads(path.read_text())
    measured = measurement.utc(doc["measured_at"])
    turns = doc["turns"]
    if (doc["flow_id"] != s["flow_id"] or not isinstance(turns, dict)
            or not s["session_id"] or s["session_id"] not in turns
            or not isinstance(doc["rollouts"], list) or not doc["rollouts"]
            or measured < start or not 0 <= (now - measured).total_seconds() <= 300):
        raise UsageError("missing_or_stale_sample")
    # A previous session may only have previewed usage via read-only next.
    # Its absence cannot be detected from the last saved responses alone.
    if set(s["budget_sessions"]) - {measurement.key(sid) for sid in turns}:
        raise UsageError("missing_session")
    selected = set()
    for sid, ids in turns.items():
        if (measurement.key(sid) not in s["budget_sessions"] or not isinstance(ids, list)
                or not ids or not all(isinstance(t, str) and t for t in ids)):
            raise UsageError("unbound_session")
        selected.update((sid, turn) for turn in ids)
    prices = doc.get("cost_usd", {})
    actors = defaultdict(Counter)
    seen, parents = {}, set()
    costs, missing = defaultdict(Decimal), set()
    for name in doc["rollouts"]:
        source = path.parent / name
        if not source.is_file():
            raise UsageError("missing_rollout")
        for rid, record in token_audit.records(source):
            at, sid, turn, tid, who, tool, usage = record
            if (sid, turn) not in selected or at < start:
                continue
            if at > now:
                raise UsageError("future_record")
            if who == "main":
                if tid != sid:
                    raise UsageError("unbound_main")
                parents.add((sid, turn))
            key = measurement.key(rid)
            fingerprint = digest([at.isoformat(), sid, turn, tid, who, tool, usage])
            if key in seen:
                if seen[key]["record"] != fingerprint:
                    raise UsageError("conflicting_response")
                continue
            actor = who if who in ("main", "auto_review") else "subagents"
            price = prices.get(rid)
            if price is None:
                missing.add(actor)
            elif type(price) not in (int, float) or not math.isfinite(price) or price < 0:
                raise UsageError("invalid_cost")
            else:
                costs[actor] += Decimal(str(price))
            seen[key] = dict(record=fingerprint, cost=price)
            actors[actor].update(usage)
    if parents != selected:
        raise UsageError("missing_main")
    old = s.get("budget_sample", {})
    if old and measured < measurement.utc(old["measured_at"]):
        raise UsageError("stale_sample")
    for key, entry in old.get("responses", {}).items():
        if (key not in seen or entry["record"] != seen[key]["record"]
                or entry["cost"] is not None and entry["cost"] != seen[key]["cost"]):
            raise UsageError("usage_regression")
    cost = sum(costs.values())
    if not math.isfinite(float(cost)):
        raise UsageError("invalid_cost")
    breakdown = {k: dict(v, cost_usd=None if k in missing else float(costs[k]))
                 for k, v in actors.items()}
    return dict(responses=seen, actors=breakdown, measured_at=measured.isoformat(),
                tokens=sum(a["total_tokens"] for a in actors.values()),
                cost_usd=None if missing else float(cost))


def report(s, *, capture=False):
    if "task_budget" not in s.get("config", {}):
        return None
    limits = limits_for(s)
    now = datetime.now(timezone.utc)
    start = measurement.utc(s["journal"][0]["at"])
    end = measurement.utc(s["journal"][-1]["at"]) if s["step"] in core.TERMINAL else now
    cycles = s["cycles"]
    used = dict(seconds=max(0, int((end-start).total_seconds())),
                review_cycles=cycles["spec_review"] + cycles["code_review"])
    unavailable = set(METERS)
    sample = s.get("budget_sample", {})
    issue = None
    if METERS.intersection(limits):
        try:
            sample = _sample(s, start, now)
        except (ValueError, KeyError, TypeError, AttributeError, OSError, OverflowError) as err:
            # Retain the last verified totals. Never admit on a partial replacement.
            issue = str(err) if isinstance(err, UsageError) else "usage_unavailable"
        else:
            if capture:
                s["budget_sample"] = sample
            unavailable = {k for k in METERS if sample[k] is None}
    used.update({k: sample.get(k) for k in METERS})
    reached = sorted(k for k, v in limits.items() if used[k] is not None and used[k] >= v)
    paused = s["step"] not in (*core.TERMINAL, "blocked") and bool(reached or unavailable.intersection(limits))
    return dict(limits=limits, used=used, unavailable=sorted(unavailable), reached=reached,
                usage_issue=issue, actors=sample.get("actors", {}), measured_at=sample.get("measured_at"), paused=paused)


class Paused(ValueError):
    def __init__(self, status):
        super().__init__("task_budget_paused: inspect next, refresh usage, extend-budget or abort")
        self.status = status


def require(s, *, persist=True):
    from . import store
    previous = s.get("budget_sample")
    result = report(s, capture=persist)
    if previous != s.get("budget_sample"):
        store.persist(s)
    if result and result["paused"]:
        raise Paused(result)
    return result
