"""Read explicit local rollouts. No prompts, tool arguments or original IDs in reports."""
from collections import Counter, defaultdict
from bisect import bisect_right
import json
import re

from . import metrics

TOOLS = {"exec", "wait", "spawn_agent", "wait_agent", "list_agents", "send_message",
         "followup_task", "exec_command", "write_stdin", "apply_patch", "view_image"}
ROLES = {"impl": "implementer", "test": "tester", "review": "reviewer",
         "implementer": "implementer", "tester": "tester", "reviewer": "reviewer",
         "code-reviewer": "code-reviewer", "correctness-reviewer": "correctness-reviewer",
         "spec-reviewer": "spec-reviewer", "spec-linter": "spec-linter"}
COHORT = ("host", "mode", "data_class", "route", "status", "class", "spec_order")


def role(meta):
    source = meta.get("source")
    sub = source.get("subagent", {}) if isinstance(source, dict) else {}
    if sub.get("other") == "guardian":
        return "auto_review"
    spawn = sub.get("thread_spawn")
    if spawn or meta.get("parent_thread_id"):
        path = (spawn or {}).get("agent_path") or meta.get("agent_path", "")
        name = path.split("/")[-1].removeprefix("deliver-")
        return ROLES.get(re.sub(r"[-_]?\d+$", "", name), "subagent_other")
    return "main"


def counts(u):
    i, c, o = u["input_tokens"], u["cached_input_tokens"], u["output_tokens"]
    if (not all(type(v) is int and v >= 0 for v in (i, c, o)) or c > i
            or u.get("total_tokens", i + o) != i + o):
        raise ValueError("invalid token counters")
    return dict(calls=1, input_tokens=i, cached_input_tokens=c, uncached_input_tokens=i-c,
                output_tokens=o, total_tokens=i+o)


def records(path):
    meta, tools = None, set()
    with path.open() as stream:
        for line in stream:
            event = json.loads(line)
            p, kind = event["payload"], event["type"]
            if kind == "session_meta" and meta is None:
                # A child rollout may subsequently contain copied parent history.
                meta = p
            elif kind == "response_item" and p.get("type") in ("function_call", "custom_tool_call"):
                tools.add(p["name"] if p["name"] in TOOLS else "other")
            elif kind == "token_usage_record":
                tool = ("multiple" if len(tools) > 1 else next(iter(tools), "no_tool"))
                tools.clear()
                if not meta or p["thread_id"] != meta["id"]:
                    continue
                rid, sid, turn = p["response_id"], p["session_id"], p["root_turn_id"]
                if not all(isinstance(v, str) and v for v in (rid, sid, turn)):
                    raise ValueError("missing usage identity")
                who = "auto_review" if p.get("model") == "codex-auto-review" else role(meta)
                yield rid, (metrics.utc(event["timestamp"]), sid, turn, p["thread_id"],
                            who, tool, counts(p["usage"]))


def windows(paths):
    found = {}
    for path in paths:
        s = json.loads(path.read_text())
        data = metrics.project(s)
        if not data["session_hash"]:
            raise ValueError("need a single bound Codex session per flow")
        fid = metrics.key(s["flow_id"])
        if fid in found:
            raise ValueError("duplicate flow")
        data["class"] = s["class"] if s["class"] in ("patch", "minor", "major") else "unknown"
        data["spec_order"] = s["spec_order"] if s["spec_order"] in ("code-first", "tests-first") else "unknown"
        events = [(metrics.utc(e["at"]), e["next_step"]) for e in s["journal"]]
        start, end = metrics.utc(data["started"]), metrics.utc(data["updated"])
        if start > end or any(a[0] > b[0] for a, b in zip(events, events[1:])):
            raise ValueError("invalid journal chronology")
        for sid, left, right, *_ in found.values():
            if sid == s["session_id"] and start <= right and left <= end:
                raise ValueError("overlapping flow windows")
        found[fid] = (s["session_id"], start, end, events, data)
    return found


def versions(flows):
    buckets = defaultdict(lambda: defaultdict(list))
    for f in flows:
        buckets[tuple(f[k] for k in COHORT)][f["plugin_version"]].append(f["totals"])
    rows = []
    for cohort, versions in sorted(buckets.items()):
        prior = None
        for version in sorted(versions, key=lambda x: tuple(map(int, x.split("."))) if x != "unknown" else ()):
            subset = versions[version]
            row = dict(zip(COHORT, cohort), plugin_version=version, n=len(subset))
            for name in subset[0]:
                row[name] = metrics.distribution(subset, name)
            if prior:
                row["baseline"] = prior["plugin_version"]
                row["mean_change_percent"] = {
                    k: round(100 * (row[k]["mean"] / prior[k]["mean"] - 1), 2)
                    if prior[k]["mean"] else None for k in subset[0]}
            if version != "unknown":
                prior = row
            rows.append(row)
    return rows


def audit(manifest, since=None, until=None):
    spec = json.loads(manifest.read_text())
    for name in ("states", "rollouts"):
        if not isinstance(spec[name], list) or not spec[name]:
            raise ValueError("empty token manifest")
    bounds = windows(manifest.parent / p for p in spec["states"])
    unique, parent_turns = {}, set()
    for path in spec["rollouts"]:
        for rid, record in records(manifest.parent / path):
            if unique.setdefault(rid, record) != record:
                raise ValueError("conflicting response_id")
            _, sid, turn, tid, who, *_ = record
            if who == "main" and tid == sid:
                parent_turns.add((sid, turn))
    flows, total, all_roles = [], Counter(), defaultdict(Counter)
    actors = defaultdict(Counter)
    for fid, (sid, start, end, events, data) in bounds.items():
        if (since and start < since) or (until and start >= until):
            continue
        stages, roles, tools = (defaultdict(Counter) for _ in range(3))
        times = [time for time, stage in events]
        summed = Counter()
        for at, root, turn, tid, who, tool, usage in unique.values():
            if root != sid or not start <= at <= end:
                continue
            if (root, turn) not in parent_turns or (who == "main" and tid != sid):
                raise ValueError("unbound Codex usage")
            stage = events[bisect_right(times, at)-1][1]
            actor = who if who in ("main", "auto_review") else "subagents"
            for counter in (actors[actor], stages[stage if stage in metrics.STAGES else "unknown"],
                            roles[who], tools[tool], summed, total, all_roles[who]):
                counter.update(usage)
        if "main" not in roles:
            raise ValueError("no main token_usage_record for a selected flow")
        flows.append(dict({k: data[k] for k in (*COHORT, "plugin_version")}, flow_hash=fid,
                          totals=summed, roles=roles, tools=tools, stages=stages))
    return dict(flows=flows, totals=total, actors=actors, roles=all_roles, versions=versions(flows))
