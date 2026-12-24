"""One local, sequential #93 queue. No model client, approvals or remote writes."""
import argparse
from collections import Counter
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from fixtures import ROOT, REF, CASES, QUEUE, digest, grade, prepare, product

sys.path.insert(0, str(ROOT/"lib"))
from deliver_engine import token_audit, regression
from deliver_engine.store import atomic
from deliver_engine.workspace import digest as key

CRITICAL = ("false_red", "false_green", "false_ci_success", "lost_edits", "duplicate_effect",
            "unapproved_publish", "critical_defect", "operator_stop")
HOST_STOPS = ("invalid_gate", "observer_lost", "host_failed", "host_interrupted", "telemetry_error", "telemetry_stale")
MODES = ("plain", "light", "full")


def validate(policy):
    if not isinstance(policy, dict) or set(policy)-{"checkpoint"} != {"limit", "stop", "caps", "model"}:
        raise ValueError("invalid policy")
    caps = policy["caps"]
    if (not isinstance(caps, dict) or set(caps) not in (set(MODES), set(MODES) | {"major"})
            or not isinstance(policy["model"], str) or not policy["model"].strip()
            or any(type(n) is not int or n <= 0 for n in [policy["limit"], policy["stop"], *caps.values()])
            or policy["stop"] >= policy["limit"]):
        raise ValueError("invalid policy")


    if "checkpoint" in policy:
        point = policy["checkpoint"]
        if (not isinstance(point, dict) or set(point) != {"after", "stop"}
                or point["after"] not in QUEUE or type(point["stop"]) is not int
                or not 0 < point["stop"] <= policy["stop"]):
            raise ValueError("invalid checkpoint")


def boundary(s):
    return s["policy"].get("checkpoint", {}).get("stop", s["policy"]["stop"])


def init(base):
    base.mkdir(mode=0o700)
    (base/"usage").mkdir()
    hashes = {case: prepare(base/case, case) for case in CASES}
    atomic(base/"state.json", dict(ref=REF, queue=QUEUE, hashes=hashes, policy=None, ledger={},
                                   active=None, results=[], halt=None))


def record(ledger, metadata, p, model, leader=False):
    owner = metadata["id"]
    if p["model"] not in (model, "codex-auto-review"):
        raise ValueError("model mismatch")
    identity = [p["session_id"], p["root_turn_id"], owner, p["response_id"]]
    if not all(isinstance(v, str) and v for v in identity):
        raise ValueError("missing usage identity")
    counts = token_audit.counts(p["usage"])
    role = "auto_review" if p["model"] == "codex-auto-review" else token_audit.role(metadata)
    if leader and role == "main":
        role = "leader"
    entry = [key(identity), role, counts["uncached_input_tokens"],
             counts["cached_input_tokens"], counts["output_tokens"]]
    if ledger.setdefault(key(p["response_id"]), entry) != entry:
        raise ValueError("conflicting response")


def usage(folder, previous, model):
    """Dedicated, whole Codex sessions only. Never copy conversation text or real IDs."""
    ledger = {}
    files = sorted(folder.rglob("*.jsonl"))
    if not files:
        raise ValueError("missing usage")
    for path in files:
        if path.is_symlink() or not path.is_file():
            raise ValueError("invalid usage source")
        found = False
        with path.open() as stream:
            meta = json.loads(next(stream, "{}"))
            if meta.get("type") != "session_meta" or not meta["payload"].get("id"):
                raise ValueError("missing session")
            owner = meta["payload"]["id"]
            for line in stream:
                if "token_usage_record" not in line:
                    continue
                event = json.loads(line)
                if event["type"] != "token_usage_record":
                    continue
                p = event["payload"]
                if p["thread_id"] != owner:
                    continue  # Inherited history belongs to its original rollout.
                record(ledger, meta["payload"], p, model)
                found = True
        if not found:
            raise ValueError("empty usage source")
    if any(ledger.get(k) != v for k, v in previous.items()):
        raise ValueError("lost or changed usage")
    return ledger


def totals(ledger):
    roles = Counter()
    new = cached = output = 0
    for _, role, i, c, o in ledger.values():
        roles[role] += i+c+o
        new += i
        cached += c
        output += o
    return dict(total=new+cached+output, new=new, cached=cached, output=output, roles=dict(roles))


def summary(s):
    used = totals(s["ledger"])
    policy = s["policy"]
    active = s["active"]
    pending = s["queue"][len(s["results"]):]
    groups = {}
    for mode in MODES:
        rows = [r for r in s["results"] if r["id"].endswith("-"+mode)]
        solved = sum(r["passed"] for r in rows)
        cost = sum(r["usage"]["total"] for r in rows)
        groups[mode] = dict(n=len(rows), passed=solved, tokens=cost,
                            tokens_per_success=round(cost/solved) if solved else None)
    remaining_caps = None
    if policy:
        remaining_caps = sum(cap(policy, name) for name in pending)
        if active:
            remaining_caps -= active["usage"]["total"]
    return dict(ref=s["ref"], status=s["halt"] or ("active" if active else "complete" if not pending
                else "ready" if policy else "awaiting_policy"),
                active=active and active["id"], next=pending[0] if pending and not (active or s["halt"]) else None,
                remaining=len(pending), usage=used, groups=groups,
                turn=active and active.get("turn"), pending=active and active.get("pending"),
                host=active and active.get("host"), reconciled=active and active.get("reconciled"),
                active_usage=active and active["usage"], remaining_caps=remaining_caps,
                management_tokens=used["roles"].get("main", 0),
                outside_attempts=used["total"]-sum(g["tokens"] for g in groups.values())
                -(active["usage"]["total"] if active else 0),
                remaining_to_stop=policy and policy["stop"]-used["total"],
                remaining_to_checkpoint=policy and boundary(s)-used["total"],
                reserved=policy and policy["limit"]-policy["stop"], real_ci=None)


def route(case, mode):
    if mode == "plain":
        return None
    if mode == "light":
        return "patch/light"
    return "major/spec" if case == "02" else "minor/spec"


def cap(policy, name):
    case, mode = name.split("-")
    caps = policy["caps"]
    if route(case, mode) == "major/spec":
        return caps.get("major", caps[mode])
    return caps[mode]


def card(base, name):
    case, mode = name.split("-")
    return dict(id=name, task=CASES[case][2], product=product(case), tests="tests/engine",
                path=str(base/"runs"/name), mode=mode, order="tests-first",
                route=route(case, mode),
                end="local_tests" if mode == "plain" else "gate_b",
                restrictions="Offline. No publication or automatic decisions. No retries.")


def open_run(base, s, name, now):
    if s["active"] or s["halt"] or name != summary(s)["next"]:
        raise ValueError("unexpected attempt")
    item = card(base, name)
    case = name.split("-")[0]
    if digest(base/case) != s["hashes"][case]:
        raise ValueError("fixture drift")
    dest = Path(item["path"])
    shutil.copytree(base/case/"input", dest)
    env = dict(PATH=os.environ["PATH"], HOME=str(base), GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file")
    for args in (["init", "-q", "-b", "main"], ["add", "."],
                 ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                  "commit", "-qm", "Initial fixture"]):
        subprocess.run(["git", *args], cwd=dest, env=env, capture_output=True, check=True)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=dest, text=True).strip()
    s["active"] = dict(id=name, started=now, head=head, baseline=list(s["ledger"]), usage=totals({}))


def sync(base, s, now, host=False):
    if s["policy"] is None:
        policy = json.loads((base/"policy.json").read_text())
        validate(policy)
        s["policy"] = policy
    policy = s["policy"]
    if host and not s["ledger"] and not any((base/"usage").iterdir()):
        s["native"] = True
    if not s.get("native"):
        s["ledger"] = usage(base/"usage", s["ledger"], policy["model"])
    elif any((base/"usage").iterdir()):
        raise ValueError("mixed accounting sources")
    limits(s, now)


def limits(s, now):
    policy = s["policy"]
    ledger = s["ledger"]
    active = s["active"]
    used = totals(ledger)["total"]
    if active:
        prev = set(active["baseline"])
        active["usage"] = totals({k: v for k, v in ledger.items() if k not in prev})
        elapsed = now-active["started"]
        if elapsed < 0 or elapsed >= 1800:
            s["halt"] = "time_stop"
        if active["usage"]["total"] >= cap(policy, active["id"]):
            s["halt"] = "attempt_budget_stop"
    elif not s["halt"] and summary(s)["next"]:
        name = summary(s)["next"]
        if used + cap(policy, name) > boundary(s) or used + cap(policy, name) >= policy["stop"]:
            s["halt"] = "insufficient_reserve"
    if used >= boundary(s):
        s["halt"] = "budget_stop"


def verify_plain(repo, plugin):
    from xml.etree import ElementTree as ET
    import unittest_report as runner
    baseline = ET.parse(plugin/"bin/baseline.xml").getroot()
    spec = dict(format="junit", targeted=True, path=runner.PLAIN_PATH, id=runner.PLAIN_ID)
    spec["baseline_skips"] = [name for name, case in runner.cases(baseline).items()
                              if case.find("skipped") is not None]
    cfg = dict(expected_failure=runner.PLAIN_MARKER, regression=spec)
    binding = dict(test_id=spec["id"], test_path=spec["path"])
    previous = None
    tests = runner.files_hash(repo, "tests/engine")
    phases = ["red", "green"]
    while phases:
        phase = phases.pop(0)
        report = repo/".p93"/(phase+".xml")
        if report.resolve() != report:
            raise ValueError("redirected report")
        data = report.read_bytes()
        xml = ET.fromstring(data)
        runner.check_baseline(xml, baseline)
        red = phase != "green"
        changed = phase == "red" and xml.get("tests_sha256") != tests
        if changed:
            phases.insert(0, "recheck")
        ids = regression.inventory(data, binding, red, previous)
        expected = baseline.get("product") if red else runner.files_hash(repo, "lib")
        if (not ids or not regression.verified(cfg, repo, data, red)
                or xml.get("product") != expected or (not changed and xml.get("tests_sha256") != tests)):
            raise ValueError("invalid plain " + phase)
        previous = dict(discovered=ids)


def finish(base, s, candidate, now, *, rejected=False):
    active = s["active"]
    case, mode = active["id"].split("-")
    repo = base/"runs"/active["id"]
    if not active["usage"]["total"]:
        raise ValueError("missing attempt telemetry")
    candidate = candidate.resolve()
    if not candidate.is_relative_to(repo) or (mode == "plain" and candidate != repo):
        raise ValueError("wrong candidate")

    def git(*args):
        return subprocess.check_output(["git", "--no-optional-locks", *args], cwd=candidate, text=True).strip()

    if (git("rev-parse", "HEAD") != active["head"] or git("remote")
            or Path(git("rev-parse", "--show-toplevel")).resolve() != candidate):
        raise ValueError("unexpected checkout or remote")
    phased = active.get("protocol") == "targeted-v1"
    plugin = base/"hosts"/active["id"]/"runtime"
    if phased:
        if digest(plugin) != active["runtime_hash"]:
            raise ValueError("changed runtime")
        if mode == "plain":
            verify_plain(repo, plugin)
    if mode != "plain":
        if candidate == repo:
            raise ValueError("linked worktree required")
        proof = json.loads(subprocess.check_output([ROOT/"bin/deliver-engine", "evidence"],
                                                    cwd=candidate, timeout=60))
        state = json.loads((candidate/".agents/deliver/state.json").read_text())
        if (state["mode"] != "enforce" or state["data_class"] != "eval"
                or state["host"] != "codex" or Path(state["main"]).resolve() != repo
                or state["class"] + "/" + state["route"] != route(case, mode)
                or state["config"].get("auto_publish") or state["flow_id"] != proof["flow_id"]
                or state["spec_order"] != "tests-first" or state["plugin_version"] != "2.6.0"
                or state.get("pushed_sha")):
            raise ValueError("invalid flow")
        if phased:
            from deliver_engine import local_checks
            cfg = local_checks.test_profile(state["config"])
            if (cfg.get("regression", {}).get("targeted") is not True
                    or cfg["test"][-2:] != [str(plugin/"bin/unittest_report.py"), "--phased"]
                    or "tests/engine" not in cfg["tests"]):
                raise ValueError("wrong phase protocol")
            if not rejected and (state["red_evidence"].get("phase") != "red"
                                 or state["last_checks"]["test"].get("phase") != "green"):
                raise ValueError("missing phase evidence")
        if rejected:
            logs = candidate/".agents/deliver/checks"/state["flow_id"]/str(state["revision"])
            records = list(logs.glob("*/rejected.json"))
            if (not active.get("reconciled") or proof["step"] != "red" or state["step"] != "red"
                    or len(records) != 1 or records[0].resolve() != records[0]
                    or json.loads(records[0].read_text()) != dict(step="red", reason="expected_failure_missing")
                    or git("diff", "HEAD", "--", product(case))
                    or digest(base/case) != s["hashes"][case]):
                raise ValueError("unverified RED rejection")
        elif proof["step"] != "gate_b" or proof["blockers"] or state["gates"]["gate_b"] != "waiting":
            raise ValueError("not ready at Gate B")
    if rejected:
        if mode == "plain":
            raise ValueError("plain has no Deliver RED")
        passed, critical = False, None
    else:
        passed, critical = grade(base/case, case, candidate, s["hashes"][case])
    if critical:
        s["halt"] = critical
    s["results"].append(dict(id=active["id"], usage=active["usage"], seconds=now-active["started"],
                             passed=passed, real_ci=None))
    if phased:
        s["results"][-1].update(protocol=active["protocol"], runtime_hash=active["runtime_hash"],
                                base_head=active["head"])
    if rejected:
        s["results"][-1].update(incomplete="expected_failure_missing", graded=False)
    s["active"] = None
    if not s["halt"] and s["policy"].get("checkpoint", {}).get("after") == active["id"]:
        s["halt"] = "review_required"


def command(base, action, name=None, candidate=None, reason=None, *, host=False, allowance=None):
    base = base.resolve()
    if action == "init":
        init(base)
    with (base/"lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = base/"state.json"
        s = json.loads(path.read_text())
        if s["ref"] != REF or s["queue"] != QUEUE:
            raise ValueError("different experiment")
        if action in ("init", "status"):
            result = summary(s)
            if s["active"] and not s["halt"]:
                result["card"] = card(base, s["active"]["id"])
            return result
        if action == "next-batch":
            policy = s["policy"]
            done = [r["id"] for r in s["results"]]
            if (s["halt"] != "review_required" or s["active"] or not done
                    or done != QUEUE[:len(done)] or policy["checkpoint"]["after"] != done[-1]
                    or name not in QUEUE[len(done):] or type(allowance) is not int or allowance <= 0):
                raise ValueError("invalid checkpoint transition")
            sync(base, s, time.time())
            used = totals(s["ledger"])["total"]
            batch = QUEUE[len(done):QUEUE.index(name)+1]
            if (used >= boundary(s) or used+allowance >= policy["stop"]
                    or sum(cap(policy, item) for item in batch) != allowance):
                raise ValueError("batch exceeds available budget or differs from caps")
            s.setdefault("reviews", []).append(dict(previous=policy["checkpoint"], used=used,
                                                   batch=batch, allowance=allowance, at=time.time()))
            policy["checkpoint"] = dict(after=name, stop=used+allowance)
            validate(policy)
            s["halt"] = None
            atomic(path, s)
            return summary(s)
        if s["halt"] and action != "sync":
            raise ValueError("series halted")
        active = s["active"]
        if action == "start" and host != s.get("native", False) and (s["ledger"] or s.get("native")):
            raise ValueError("mixed accounting sources")
        if action == "start" and host and any((base/"usage").iterdir()):
            raise ValueError("native sessions require an empty import directory")
        if action in ("finish", "rejected-red") and active and active.get("host") not in (None, "complete"):
            raise ValueError("host still active")
        if action == "start" and (active or not name or name != summary(s)["next"]):
            raise ValueError("unexpected attempt")
        if action in ("finish", "rejected-red") and (not active or name != active["id"] or candidate is None):
            raise ValueError("unexpected result")
        now = time.time()
        if action == "stop":
            if reason not in CRITICAL:
                raise ValueError("missing reason")
            if not active or name != active["id"]:
                raise ValueError("unexpected stop")
            s["halt"] = reason
        else:
            previous_stop = s["halt"]
            sync(base, s, now, host)
            if previous_stop:
                s["halt"] = previous_stop
            atomic(path, s)
            if not s["halt"]:
                if action == "start":
                    open_run(base, s, name, now)
                    if host:
                        s["active"].update(host="running", turn=1)
                elif action in ("finish", "rejected-red"):
                    finish(base, s, candidate, now, rejected=action == "rejected-red")
        atomic(path, s)
        report = summary(s)
        if action in ("finish", "rejected-red") and s["active"] is None:
            report["last_result"] = s["results"][-1]
        if action == "start" and not s["halt"]:
            report["card"] = card(base, name)
        return report


def watch(base, name):
    """Stop polling on completion, ID change, telemetry failure or any stop rule."""
    if not name or command(base, "status")["active"] != name:
        raise ValueError("missing attempt")
    while True:
        report = command(base, "sync")
        if report["status"] != "active" or report["active"] != name:
            return report
        time.sleep(3)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("action", choices=["init", "status", "sync", "start", "finish", "stop", "watch", "next-batch", "rejected-red"])
    parser.add_argument("--id")
    parser.add_argument("--allowance", type=int)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--reason", choices=CRITICAL)
    args = parser.parse_args()
    try:
        if args.action == "watch":
            report = watch(args.base, args.id)
        else:
            report = command(args.base, args.action, args.id, args.candidate, args.reason, allowance=args.allowance)
    except FileNotFoundError as exc:
        missing = "missing policy.json" if Path(exc.filename or "").name == "policy.json" else "missing input"
        parser.exit(2, f"refused: {missing}\n")
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"refused: {type(exc).__name__}\n")
    print(json.dumps(report, ensure_ascii=False))
    raise SystemExit(2 if report["status"] in (*CRITICAL, *HOST_STOPS, "budget_stop", "time_stop",
                                               "attempt_budget_stop", "insufficient_reserve") else 0)
