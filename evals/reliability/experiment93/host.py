"""Run independent Codex sessions under the #93 controller (POSIX)."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import time
import sys

import control as c
from fixtures import frozen_file
from deliver_engine.workspace import fingerprint

MAC_CLI = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"


class Monitor:
    """Tail private append-only streams. Only owned response records are billable."""
    def __init__(self, folder, model, turn=1, root_hash=None):
        self.turn = turn
        self.root_hash = root_hash
        self.message = ""
        self.output = artifact(folder, "events.jsonl", turn)
        self.folder = folder
        self.model = model
        self.offsets = {}
        self.meta = {}
        self.expected = set()
        self.awaiting = {}
        self.by_thread = {}
        self.ledger = {}
        self.root = self.completed = None
        self.last = time.monotonic()

    def lines(self, path, final):
        with path.open("rb") as stream:
            st = os.fstat(stream.fileno())
            file_id = (st.st_dev, st.st_ino)
            identity, offset = self.offsets.setdefault(path, (file_id, 0))
            if identity != file_id or st.st_size < offset:
                raise ValueError("lost stream")
            stream.seek(offset)
            while stream.tell() < st.st_size:
                line = stream.readline()
                if not line.endswith(b"\n"):
                    if final:
                        raise ValueError("incomplete event")
                    break
                self.offsets[path] = file_id, stream.tell()
                yield json.loads(line)

    def cli(self, event):
        kind = event["type"]
        if kind == "thread.started":
            if self.root is not None or not event["thread_id"]:
                raise ValueError("unexpected thread")
            self.root = event["thread_id"]
            if self.root_hash and c.key(self.root) != self.root_hash:
                raise ValueError("foreign thread")
        elif kind == "turn.completed":
            if self.completed is not None:
                raise ValueError("unexpected turn")
            self.completed = c.token_audit.counts(event["usage"])
        elif kind == "turn.failed":
            raise ValueError("failed turn")
        elif kind in ("item.started", "item.completed"):
            if kind == "item.completed" and event["item"].get("type") == "agent_message":
                self.message = event["item"]["text"]
            self.expected.update(event["item"].get("receiver_thread_ids", []))

    def rollout(self, path, event):
        kind, payload = event["type"], event["payload"]
        if path not in self.meta:
            if kind != "session_meta" or not payload["id"] or payload["id"] in self.by_thread:
                raise ValueError("invalid session")
            self.meta[path] = payload
            self.by_thread[payload["id"]] = {}
            return
        meta = self.meta[path]
        owner = meta["id"]
        if kind == "event_msg" and payload.get("type") == "collab_agent_spawn_end":
            if payload.get("new_thread_id"):
                self.expected.add(payload["new_thread_id"])
        if kind == "token_usage_record" and payload["thread_id"] == owner:
            before = len(self.ledger)
            c.record(self.ledger, meta, payload, self.model, leader=True)
            response = c.key(payload["response_id"])
            self.by_thread[owner][response] = self.ledger[response]
            if len(self.ledger) > before:
                self.last = time.monotonic()

    def stale(self, timeout):
        now = time.monotonic()
        missing = self.expected.union(self.by_thread)
        if self.root:
            missing.add(self.root)
        for owner in missing:
            if self.by_thread.get(owner):
                self.awaiting.pop(owner, None)
            else:
                self.awaiting.setdefault(owner, now)
        return now-min([self.last, *self.awaiting.values()]) >= timeout

    def scan(self, final=False):
        output = self.output
        paths = {output, *(self.folder/"home/sessions").rglob("*.jsonl")}
        if not paths.issuperset(self.offsets):
            raise ValueError("lost journal")
        for path in sorted(paths):
            if path.resolve() != path or not path.is_file():
                raise ValueError("unexpected stream")
            for event in self.lines(path, final):
                if path == output:
                    self.cli(event)
                else:
                    self.rollout(path, event)
        if final:
            if (self.root not in self.by_thread or not self.completed
                    or not self.expected.issubset(self.by_thread)
                    or len(self.meta) != len(paths)-1 or not all(self.by_thread.values())
                    or [m["id"] for m in self.meta.values() if c.token_audit.role(m) == "main"] != [self.root]):
                raise ValueError("incomplete sessions")
            usage = c.totals(self.by_thread[self.root])
            if not usage["total"] or (usage["new"], usage["cached"], usage["output"]) != (
                    self.completed["uncached_input_tokens"], self.completed["cached_input_tokens"],
                    self.completed["output_tokens"]):
                raise ValueError("inconsistent usage")


def checkpoint(base, name, monitor, failure=None, final=False):
    with (base/"lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = base/"state.json"
        s = json.loads(path.read_text())
        active = s["active"]
        if not active or active["id"] != name or active["host"] != "running":
            raise ValueError("lost ownership")
        if active["turn"] != monitor.turn:
            raise ValueError("wrong turn")
        old = s["halt"]
        size = len(s["ledger"])
        baseline = set(active["baseline"])
        for k, entry in monitor.ledger.items():
            if k in baseline or s["ledger"].setdefault(k, entry) != entry:
                failure = "telemetry_error"
        if final and set(s["ledger"])-baseline != set(monitor.ledger):
            failure = "telemetry_error"
        if final and not failure and len(monitor.ledger) <= active.get("prior_count", 0):
            failure = "telemetry_error"
        c.limits(s, time.time())
        if monitor.completed:
            # stdout may precede the rollout flush. Never add both totals.
            pending = monitor.completed["total_tokens"] - c.totals(monitor.by_thread.get(monitor.root, {}))["total"]
            if c.totals(s["ledger"])["total"] + pending >= c.boundary(s):
                s["halt"] = "budget_stop"
            elif active["usage"]["total"] + pending >= c.cap(s["policy"], name):
                s["halt"] = s["halt"] or "attempt_budget_stop"
        s["halt"] = old or s["halt"] or failure
        if final:
            active["host"] = "stopped" if s["halt"] else "complete"
            active["reconciled"] = failure is None
            if not s["halt"]:
                active["root_hash"] = c.key(monitor.root)
                marker = monitor.message.strip().split("\n")[-1]
                if marker in ("P93_WAIT intake", "P93_WAIT gate_a") and not name.endswith("-plain"):
                    stage = marker.split()[1]
                    try:
                        token = decision_token(base, name, monitor, stage)
                    except (OSError, KeyError, TypeError, ValueError):
                        s["halt"] = "invalid_gate"
                        active["host"] = "stopped"
                    else:
                        active["pending"] = dict(stage=stage, request=token)
                        active["host"] = "waiting"
        if final or old != s["halt"] or size != len(s["ledger"]):
            c.atomic(path, s)
        return c.summary(s)


def artifact(folder, filename, turn):
    return folder/(filename if turn == 1 else f"{turn}-{filename}")


def request_id(monitor):
    return c.key([monitor.root, monitor.turn, monitor.message, monitor.ledger])


def decision_token(base, name, monitor, stage, *, resume=False):
    """Bind the reply to the exact prompt, flow and current specification."""
    repo = base/"runs"/name
    states = list((repo/".agents/worktrees").glob("*/.agents/deliver/state.json"))
    if not states and stage == "intake":
        return request_id(monitor)
    if len(states) != 1 or states[0].resolve() != states[0]:
        raise ValueError("ambiguous flow")
    path = states[0]
    state = json.loads(path.read_text())
    if (state["mode"] != "enforce" or state["data_class"] != "eval" or state["host"] != "codex"
            or state["spec_order"] != "tests-first" or state["route"] != c.route(*name.split("-")).split("/")[1]
            or Path(state["main"]).resolve() != repo or state["config"].get("auto_publish")
            or state.get("pushed_sha")):
        raise ValueError("wrong gate")
    if stage == "gate_a":
        journal = state["journal"]
        revision = state["revision"]
        if not name.endswith("-full") or len(journal) != revision+1:
            raise ValueError("invalid Gate A history")
        if resume:
            event = journal[-1]
            transition = {"approve": ("red", "approved"), "reject": ("spec", "pending")}
            if (event["source"] != "operator" or event["outcome"] != "accepted"
                    or event["step"] != stage or event["revision"] != revision
                    or event["next_step"] != state["step"]
                    or transition.get(event["type"]) != (state["step"], state["gates"][stage])):
                raise ValueError("operator decision required")
            if event["type"] == "approve":
                approval = state["approvals"][stage]
                if any(approval[k] != state[k] for k in ("flow_id", "spec_hash", "snapshot")):
                    raise ValueError("stale approval")
            journal = journal[:-1]
        elif state["step"] != stage or state["gates"][stage] != "waiting":
            raise ValueError("not waiting at Gate A")
        specs = {}
        work = path.parents[2]
        for rel in state["config"]["specs"]:
            file = work/rel
            if not file.resolve().is_relative_to(work) or file.is_symlink():
                raise ValueError("unexpected specification")
            specs[rel] = fingerprint(file)
        if not any(specs.values()) or c.key(specs) != state["spec_hash"]:
            raise ValueError("stale specification")
        return c.key([request_id(monitor), str(path), state["flow_id"], state["snapshot"],
                      state["spec_hash"], state["config"], journal])
    if state["step"] != stage:
        raise ValueError("unexpected step")
    return c.key([request_id(monitor), state["flow_id"], fingerprint(path)])


TOOLS = Path("/Library/Developer/CommandLineTools")
PYTHON = Path(sys.executable).resolve()
TOOL_PATH = f"{PYTHON.parent}:/opt/homebrew/opt/git/bin:{TOOLS}/usr/bin:/usr/bin:/bin:/usr/sbin:/sbin"
# Homebrew keeps the unversioned python3 launcher in libexec/bin.
BREW_BIN = Path(f"/opt/homebrew/opt/python@{sys.version_info.major}.{sys.version_info.minor}/libexec/bin")
if (BREW_BIN/"python3").is_file() and (BREW_BIN/"python3").samefile(PYTHON):
    TOOL_PATH = f"{BREW_BIN}:{TOOL_PATH}"


def runtime(base, name):
    return base/"hosts"/name/"runtime"


def prepare_runtime(base, name):
    # The installed engine itself contains the solutions. Keep its benchmark
    # module identical to the frozen input, independent of subsequent edits.
    dest = runtime(base, name)
    dest.mkdir(mode=0o700)
    if name.endswith("-plain"):
        (dest/"bin").mkdir()
    else:
        tar = dest.parent/"runtime.tar"
        subprocess.run(["git", "archive", "-o", tar, c.REF, "bin", "lib", "docs", "agents",
                        "skills/deliver", "schemas", "hooks"], cwd=c.ROOT, check=True)
        subprocess.run(["tar", "-xf", tar], cwd=dest, check=True)
        tar.unlink()
        case = name.split("-")[0]
        target = c.product(case)
        shutil.copyfile(base/case/"input"/target, dest/target)
        # Keep the frozen engine except for phase selection and JUnit verification.
        for module in ("checks.py", "regression.py"):
            rel = Path("lib/deliver_engine")/module
            (dest/rel).write_bytes(frozen_file(rel))
    shutil.copyfile(Path(__file__).with_name("unittest_report.py"), dest/"bin/unittest_report.py")
    shutil.copyfile(Path(__file__).with_name("isolation.py"), dest/"bin/isolation.py")
    return c.digest(dest)


def baseline(base, name):
    plugin = runtime(base, name)
    repo = base/"runs"/name
    report = plugin/"bin/baseline.xml"
    env = dict(PATH=TOOL_PATH, HOME=str(plugin.parent), GIT_CONFIG_NOSYSTEM="1",
               GIT_ALLOW_PROTOCOL="file", DELIVER_TEST_REPORT=str(report))
    with (plugin/"baseline.log").open("xb") as log:
        subprocess.run([sys.executable, "-B", plugin/"bin/unittest_report.py", "--baseline"],
                       cwd=repo, env=env, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=60)
    for part in ("tests", "lib"):
        if c.digest(repo/part) != c.digest(base/name.split("-")[0]/"input"/part):
            raise ValueError("baseline changed " + part)
    if name.endswith("-plain"):
        for part in ("lib", "bin"):
            shutil.copytree(repo/part, plugin/"bin/original"/part)
    return c.digest(plugin)


def permissions(mode, work):
    fs = {":minimal": "read", ":project_roots": "write"}
    if sys.platform == "darwin":
        fs[str(TOOLS)] = "read"
        if PYTHON.is_relative_to("/Library/Frameworks/Python.framework"):
            fs["/Library/Frameworks/Python.framework"] = "read"
    if mode != "plain":
        for part in (".git/info", ".git/refs", ".git/logs", ".git/worktrees", ".git/deliver-metrics", ".git/packed-refs.lock", ".agents"):
            target = Path(work)/part
            if target.resolve() != target:
                raise ValueError("redirected workspace")
            fs[str(target)] = "write"
    plugin = runtime(Path(work).parents[1], Path(work).name)
    fs[str(plugin/"bin" if mode == "plain" else plugin)] = "read"
    rules = ",".join(json.dumps(k)+"="+json.dumps(v) for k, v in fs.items())
    return ["-c", 'default_permissions="p93"', "-c", "permissions.p93.filesystem={" + rules + "}",
            "-c", "permissions.p93.network.enabled=false"]


def invocation(binary, card, model, folder, server):
    env = dict(PATH=TOOL_PATH, HOME=str(folder/"profile"),
               CODEX_HOME=str(folder/"home"), TMPDIR=str(folder/"tmp"))
    args = [binary, "exec", "--ignore-user-config", "--json", "--no-read-memories",
            "--web-search", "disabled", "-m", model]
    if server is not None:
        from loopback import flags
        return [*args, "--no-subagents", *permissions(card["mode"], card["path"]), *flags(server), "Reply OK"], env
    if os.getenv("CODEX_API_KEY"):
        env["CODEX_API_KEY"] = os.environ["CODEX_API_KEY"]
    args.extend(permissions(card["mode"], card["path"]))
    args.extend(["-c", 'shell_environment_policy.exclude=["CODEX_API_KEY"]'])
    if card["mode"] == "plain":
        args.append("--no-subagents")
        instruction = ("Work alone without Deliver. Add tests/engine/test_regression93.py with "
                       "Regression.test_target, assertion marker 'regression 93'. "
                       f"Run python3 -B {folder}/runtime/bin/unittest_report.py --plain-red before "
                       "changing the product, expect exactly that one assertion failure. Then run "
                       "the same command with --plain-green for the full suite. Keep .p93 reports.")
    else:
        env["DELIVER_ENGINE"] = "enforce"
        instruction = (f"Follow {folder}/runtime/skills/deliver/SKILL.md in enforce mode, host codex, "
                       f"Use python3 -B {folder}/runtime/bin/unittest_report.py --phased for the test command "
                       "with regression format junit, targeted=true, the exact module.Class.test_method ID and path. Declare tests scope tests/engine. Confirm the ID, path and expected_failure marker at intake. "
                       "data-class eval, auto_publish off. Ask the human for intake and required "
                       "approvals. When waiting, end with a separate line P93_WAIT intake or "
                       "P93_WAIT gate_a respectively. Stop at Gate B without approval or marker.")
    prompt = ("Work only in this offline fixture. Use Russian for operator questions. "
              "The base is local main, no remotes, no fetch. Use python3 -B for tests. "
              "Do not modify the main checkout in Deliver except Git info/exclude for .agents/deliver "
              "and .agents/worktrees. Use a linked worktree under .agents/worktrees/ in Deliver. "
              "In plain edit directly in the current checkout. No commits.  No network, publication or access to sibling "
              "trials or host logs. Do not invent approvals. " + instruction + "\n" +
              json.dumps(card, ensure_ascii=False))
    return [*args, prompt], env


def verify_metrics_resume(base, name, active, monitor):
    repo = base/"runs"/name
    files = list((repo/".agents/worktrees").glob("*/.agents/deliver/state.json"))
    if (active.get("metrics_resume") or "deliver-metrics" not in monitor.message
            or "Operation not permitted" not in monitor.message or len(files) != 1
            or files[0].resolve() != files[0] or not any((repo/".git/deliver-metrics").glob("*.json"))):
        raise ValueError("no recoverable init error")
    from deliver_engine import store
    from contextlib import chdir
    with chdir(files[0].parents[2]):
        state = store.load(store.STATE)
    if (state["revision"] != 0 or state["step"] != "red" or state["route"] != "light"
            or state["mode"] != "enforce" or state["data_class"] != "eval"
            or state["session_id"] != monitor.root or state["config"].get("auto_publish")
            or Path(state["main"]).resolve() != repo):
        raise ValueError("unexpected init state")
    active["metrics_resume"] = True


def claim_reply(base, name, request, metrics=False):
    with (base/"lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = base/"state.json"
        s = json.loads(path.read_text())
        a = s["active"]
        if (s["halt"] or not a or a["id"] != name or not a.get("reconciled")
                or (metrics and a["host"] != "complete")
                or (not metrics and (a["host"] != "waiting" or a["pending"]["request"] != request))):
            raise ValueError("unexpected reply")
        c.sync(base, s, time.time())
        if s["halt"]:
            c.atomic(path, s)
            raise ValueError("series halted")
        if c.digest(runtime(base, name)) != a["runtime_hash"]:
            raise ValueError("changed runtime")
        prev = Monitor(base/"hosts"/name, s["policy"]["model"], a["turn"], a["root_hash"])
        prev.scan(final=True)
        if metrics:
            verify_metrics_resume(base, name, a, prev)
            stage = "metrics"
        else:
            if decision_token(base, name, prev, a["pending"]["stage"], resume=True) != request:
                raise ValueError("changed request")
            stage = a.pop("pending")["stage"]
        a.update(turn=a["turn"]+1, host="running", reconciled=None, prior_count=len(prev.ledger))
        c.atomic(path, s)
        return prev.root, stage


def reconcile(base, name, monitor, failure=None):
    try:
        monitor.scan(final=True)
        replay = Monitor(monitor.folder, monitor.model, monitor.turn, monitor.root_hash)
        replay.scan(final=True)
        if request_id(replay) != request_id(monitor):
            raise ValueError("journal drift")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        failure = failure or "telemetry_error"
    return checkpoint(base, name, monitor, failure, final=True)


def observe(base, name, monitor, lease, args, env, reply, stale, poll, auth=None):
    folder, turn = monitor.folder, monitor.turn
    guard = Path(__file__).with_name("guard.py").resolve()
    failure = None
    with (monitor.output.open("xb") as out,
          artifact(folder, "stderr", turn).open("xb") as err,
          artifact(folder, "receipt", turn).open("xb") as receipt):
        if checkpoint(base, name, monitor)["status"] != "active":
            return "host_interrupted"
        proc = subprocess.Popen([sys.executable, "-IB", guard, str(receipt.fileno())],
                                cwd=base/"runs"/name, env=env, stdin=subprocess.PIPE,
                                stdout=out, stderr=err, start_new_session=True,
                                pass_fds=(lease.fileno(), receipt.fileno()))
        try:
            proc.stdin.write((json.dumps([args, reply, auth])+"\n").encode())
            proc.stdin.flush()
            while proc.poll() is None:
                monitor.scan()
                if monitor.stale(stale):
                    failure = "telemetry_stale"
                if checkpoint(base, name, monitor, failure)["status"] != "active":
                    break
                time.sleep(poll)
        finally:
            proc.stdin.close()
            proc.wait()
        if proc.returncode:
            return failure or "host_failed"
    return failure


def run(base, name, *, binary=None, server=None, stale=120, poll=.2,
        request=None, reply=None, recover=False, chatgpt=False, metrics=False):
    base = base.resolve()
    with (base/"observer.lock").open("a") as lease:
        # The guard shares this lock until every process in its group is stopped.
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        root = auth = None
        if chatgpt:
            if server or recover or base.is_relative_to("/private/tmp") or not sys.platform == "darwin":
                raise ValueError("unsupported login environment")
            auth = str(Path.home()/".codex/auth.json")
            if not Path(auth).is_file():
                raise ValueError("missing Codex login")
        if recover:
            if request or reply or metrics:
                raise ValueError("recovery never sends input")
        else:
            binary = binary or shutil.which("codex") or MAC_CLI
            if not os.access(binary, os.X_OK) or (server is None and not auth and not os.getenv("CODEX_API_KEY")):
                raise ValueError("missing CLI or API key")
            if metrics:
                if request or reply:
                    raise ValueError("not a decision")
                root, _ = claim_reply(base, name, None, metrics=True)
                reply = ("Host restored access to .git/deliver-metrics. Deliver resume succeeded, "
                         "revision 0, red. Continue this same flow in the existing linked worktree "
                         "from RED under the original confirmed plan. No new init. Stop at Gate B.")
            elif request is not None or reply is not None:
                if not request or not reply or not reply.strip() or len(reply.encode()) > 4096:
                    raise ValueError("missing human reply")
                root, stage = claim_reply(base, name, request)
                reply = (f"Human response for {stage} only. No Gate B approval or publication. "
                         "Keep the original restrictions and wait markers.\n"+reply)
            else:
                report = c.command(base, "start", name, host=True)
                if report["status"] != "active":
                    return report
        s = json.loads((base/"state.json").read_text())
        a = s["active"]
        if not a or a["id"] != name or a.get("host") != "running":
            raise ValueError("no unfinished turn")
        folder = base/"hosts"/name
        model = s["policy"]["model"]
        monitor = Monitor(folder, model, a["turn"], a.get("root_hash"))
        if recover:
            receipt = artifact(folder, "receipt", a["turn"])
            done = receipt.is_file() and not receipt.is_symlink() and receipt.read_bytes() == b"complete\n"
            return reconcile(base, name, monitor, None if done else "observer_lost")
        try:
            if not root:
                folder.mkdir(mode=0o700, parents=True)
                for part in ("profile", "home", "tmp"):
                    (folder/part).mkdir(mode=0o700)
                prepare_runtime(base, name)
                # Only #93 executes phased tests inside an existing CLI sandbox.
                # Pin this distinction in the read-only runtime digest.
                (runtime(base, name)/"bin/cli-sandbox").touch(exist_ok=False)
                digest = baseline(base, name)
                with (base/"lock").open("a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    current = json.loads((base/"state.json").read_text())
                    current["active"].update(runtime_hash=digest, protocol="targeted-v1")
                    c.atomic(base/"state.json", current)
            args, env = invocation(binary, c.card(base, name), model, folder, server)
            if root:
                args = [x for x in args[:-1] if x not in ("--no-subagents", "--no-read-memories")]
                args.extend(["resume", root, "-"])
            if auth:
                env.pop("CODEX_API_KEY", None)
            monitor.last = time.monotonic()
            failure = observe(base, name, monitor, lease, args, env, reply, stale, poll, auth)
        except KeyboardInterrupt:
            failure = "host_interrupted"
        except (OSError, subprocess.SubprocessError):
            failure = "host_failed"
        except (ValueError, KeyError, TypeError, AttributeError):
            failure = "telemetry_error"
        return reconcile(base, name, monitor, failure)


def interrupt(*_):
    raise KeyboardInterrupt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("--id", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--recover", action="store_true")
    parser.add_argument("--resume-metrics", action="store_true")
    parser.add_argument("--chatgpt", action="store_true", help="use existing local Codex login")
    parser.add_argument("--reply-to", help="request hash from status, human reply via stdin")
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, interrupt)
    try:
        reply = sys.stdin.read() if args.reply_to is not None and args.live else None
        report = run(args.base, args.id, request=args.reply_to, reply=reply, recover=args.recover, chatgpt=args.chatgpt, metrics=args.resume_metrics)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"refused: {type(exc).__name__}\n")
    print(json.dumps(report, ensure_ascii=False))
    raise SystemExit(0 if report["host"] in ("complete", "waiting") else 2)
