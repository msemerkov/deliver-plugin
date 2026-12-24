"""Nine reviews per block. Each past block is retained for audit only on live hosts. No model access unless explicitly invoked with --live."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import prepare

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
OLD = HERE.parents[1]/"experiment93"
sys.path.insert(0, str(OLD))
import control as c
import host

STOP, LIMIT = 1_800_000, 2_000_000
MODEL = "gpt-6.3-astra"
FROZEN = "c436301b871c87ab5e240c9400ddb363583b1a5a5fd0fd55f5a0fbc56807bb13"
require = prepare.require


def policy(block):
    require(type(block) is int and block in (1, 2, 3, 4), "unsupported block")
    return (STOP, LIMIT) if block == 1 else (675_000, 750_000)


def plan(block=1):
    stop, _ = policy(block)
    require(hashlib.sha256(prepare.LOCK.read_bytes()).hexdigest() == FROZEN, "manifest drift")
    data = prepare.frozen()
    jobs = [(r["key"], role, r["cap_per_session"] if block == 1 else 75_000) for r in data["plan"]
            if r["block"] == block for role in r["order"]]
    require(len(jobs) == 9 and sum(j[2] for j in jobs) == stop, "wrong block")
    return jobs


def reviewer(role):
    return "deliver-code-reviewer" if role == "rules" else "deliver-correctness-reviewer"


def prompt(work, role):
    name = reviewer(role)
    doc = (ROOT/"agents"/(name+".md")).read_text().split("---", 2)[2]
    doc = doc.partition("## Return value")[0]
    scope = (work/"SPEC.md").read_text().split("Allowed files: ")[1].strip()
    return f"""Perform one independent offline code review. Work alone, no delegation or network.
Review only the working tree against HEAD. Read SPEC.md and PROFILE.md.
Use git --no-optional-locks diff HEAD and python3 -B for any local tests.
The checkout is read-only. Do not edit files. This is a standalone review, no delivery workflow.
Role: {name}. review_scope: {role}. scope_paths: {scope}
No prior report. Follow the reviewer guidance below with this transport override:
report_path is your final answer. Return only the complete JSON object, no file or markdown.
Use diff_base "HEAD". Do not include private paths. No other report_fields are required.
{doc}
Return the JSON object itself as the final answer. Do not create a file."""


def permissions(work):
    fs = {":minimal": "read", str(work): "read"}
    if sys.platform == "darwin":
        fs[str(host.TOOLS)] = "read"
        if host.PYTHON.is_relative_to("/Library/Frameworks/Python.framework"):
            fs["/Library/Frameworks/Python.framework"] = "read"
    rules = ",".join(json.dumps(k)+'="read"' for k in fs)
    return ["-c", 'default_permissions="p94"', "-c", "permissions.p94.filesystem={"+rules+"}",
            "-c", "permissions.p94.network.enabled=false"]


def environment(folder):
    return dict(PATH=host.TOOL_PATH, HOME=str(folder/"profile"), CODEX_HOME=str(folder/"home"),
                TMPDIR=str(folder/"tmp"), GIT_OPTIONAL_LOCKS="0", PYTHONDONTWRITEBYTECODE="1")


def stop_reason(state, monitor, cap):
    # stdout can arrive ahead of the session journal. Never add the same tokens twice.
    used = c.totals(monitor.ledger)["total"]
    if monitor.completed:
        used += max(0, monitor.completed["total_tokens"] -
                    c.totals(monitor.by_thread.get(monitor.root, {}))["total"])
    state["pending"] = used
    stop, _ = policy(state.get("block", 1))
    if state["total"] + used >= stop:
        return "block_stop"
    if used >= cap:
        return "session_stop"
    if len(monitor.by_thread) > 1 or monitor.expected:
        return "unexpected_delegation"
    if set(state["ledger"]).intersection(monitor.ledger):
        return "duplicate_response"
    if monitor.root and c.key(monitor.root) in state["threads"]:
        return "reused_session"


def report(folder, message, role):
    doc = json.loads(message)
    require(doc["reviewer"] == reviewer(role) and doc["diff_base"] == "HEAD", "wrong role or base")
    require(all(i["source"] == reviewer(role) for i in doc["issues"]), "wrong issue source")
    path = folder/"review.json"
    c.atomic(path, doc)
    subprocess.run([ROOT/"bin/validate-review-json.sh", path], check=True,
                   capture_output=True, timeout=10)
    return doc


def observe(folder, lease, args, monitor, auth, state, cap, save, stale=120):
    failure = None
    with (monitor.output.open("xb") as out, (folder/"stderr").open("xb") as err,
          (folder/"receipt").open("xb") as receipt):
        proc = subprocess.Popen([sys.executable, "-IB", OLD/"guard.py", str(receipt.fileno())],
                                cwd=folder/"work", env=environment(folder), stdin=subprocess.PIPE,
                                stdout=out, stderr=err, start_new_session=True,
                                pass_fds=(lease.fileno(), receipt.fileno()))
        try:
            proc.stdin.write((json.dumps([args, None, auth])+"\n").encode())
            proc.stdin.flush()
            start = time.monotonic()
            while proc.poll() is None:
                monitor.scan()
                failure = stop_reason(state, monitor, cap)
                if not failure and (folder.parent/"STOP").exists():
                    failure = "operator_stop"
                if not failure and (monitor.stale(stale) or time.monotonic()-start >= 1800):
                    failure = "timeout"
                save()
                if failure:
                    break
                time.sleep(.15)
        finally:
            proc.stdin.close()
            proc.wait()
    monitor.scan()
    reason = stop_reason(state, monitor, cap)
    if failure or reason:
        raise ValueError(failure or reason)
    require(not proc.returncode and (folder/"receipt").read_bytes() == b"complete\n", "host_failed")
    final = host.Monitor(folder, monitor.model)
    final.scan(final=True)
    require(final.ledger == monitor.ledger and final.root == monitor.root, "telemetry_changed")
    require(not stop_reason(state, final, cap), "unreconciled budget")
    return final


def run(base, *, block=1, live=False, server=None, stale=120):
    require(live == (server is None), "select one transport")
    stop, limit = policy(block)
    require(not live or block == 4, "live runs restricted to block 4")
    base = base.resolve()
    require(not base.is_relative_to(ROOT) and not base.is_relative_to("/private/tmp"), "unsafe parent")
    auth = None
    if live:
        auth = str(Path.home()/".codex/auth.json")
        require(Path(auth).is_file() and sys.platform == "darwin", "local login required")
    jobs = plan(block)
    base.mkdir(mode=0o700, exist_ok=False)
    state = dict(status="starting", model=MODEL if live else "fixture", total=0, pending=0,
                 block=block, limit=limit, stop=stop, ledger={}, threads=[], results=[], active=None)
    def save():
        c.atomic(base/"state.json", state)

    with (base/"lock").open("x") as lease:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        save()
        for index, (key, role, cap) in enumerate(jobs, 1):
            folder = base/f"{index:02}"
            work = folder/"work"
            monitor = host.Monitor(folder, state["model"])
            try:
                require(state["total"] + cap <= stop and not (base/"STOP").exists(), "no_admission")
                folder.mkdir(mode=0o700)
                for name in ("profile", "home", "tmp"):
                    (folder/name).mkdir(mode=0o700)
                prepare.export(key, work)
                before = c.digest(work)
                args = [host.MAC_CLI, "exec", "--ignore-user-config", "--json", "--no-read-memories",
                        "--web-search", "disabled", "--no-subagents", "-m", state["model"],
                        *permissions(work)]
                if server is not None:
                    import loopback
                    args.extend(loopback.flags(server))
                    server.answer = json.dumps(dict(reviewer=reviewer(role), diff_base="HEAD",
                                               verdict="NO_OBJECTIONS", issues=[]))
                args.append(prompt(work, role))
                state.update(status="running", active=index, pending=0)
                save()
                start = time.monotonic()
                final = observe(folder, lease, args, monitor, auth, state, cap, save, stale)
                seconds = round(time.monotonic()-start, 3)
                require(not (folder/"home/auth.json").is_symlink(), "login link not removed")
                require(c.digest(work) == before, "snapshot_changed")
                doc = report(folder, final.message, role)
                usage = c.totals(final.ledger)
                state["ledger"].update(final.ledger)
                state["threads"].append(c.key(final.root))
                state["total"] += usage["total"]
                state["results"].append(dict(index=index, key=key, role=role, cap=cap,
                                              seconds=seconds, usage=usage, snapshot=before,
                                              report_hash=c.key(doc)))
                state.update(active=None, pending=0)
                save()
                print(index, usage["total"], state["total"], flush=True)
            except BaseException as exc:
                state["status"] = "halted"
                state["failure"] = str(exc) if type(exc) is ValueError else type(exc).__name__
                try:
                    if monitor.output.exists():
                        monitor.scan()
                        stop_reason(state, monitor, cap)
                finally:
                    save()
                raise
        state.update(status="review_required")
        save()
    return state


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("base", type=Path)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--block", type=int, required=True, choices=[4])
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, host.interrupt)
    run(args.base, block=args.block, live=True)
