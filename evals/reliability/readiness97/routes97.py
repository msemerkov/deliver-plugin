"""Metered synthetic light and full routes. No project prompts, tools or remote Git."""
import argparse
from contextlib import contextmanager, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from live97 import Channel, Ledger, MODEL, PIN, Stop, require, subscription
from quota97 import OfflineSource
from steps97 import PROVIDER, launch

# Separate bounds for input and output on each isolated tiny single-response turn.
BOUND = 300_000
TASKS = {
    "intake": ("lead", "The initial value is old. The requested replacement is fixed97. Return the replacement.", "fixed97"),
    "spec": ("spec", "The required outputs are a value and a matching detail. Return their count as a digit.", "2"),
    "red": ("tests", "A regression asserts the requested value fixed97 instead of old. Return the expected value.", "fixed97"),
    "implement": ("implementation", "Prefix fixed97 with fixture and one space. Return the resulting text.", "fixture fixed97"),
    "green": ("lead", "Exit 0 means PASS. A test exited 0. Return PASS or FAIL.", "PASS"),
    "review": ("reviewer", "Expected pair: fixed97 and fixture fixed97. Actual pair: fixed97 and fixture fixed97. Return MATCH or DIFFER.", "MATCH"),
    "gate_b": ("lead", "An operator decision is pending. Return WAIT if pending, otherwise READY.", "WAIT"),
    "ci": ("lead", "A check is still running. Return WAIT if unfinished, otherwise FINISHED.", "WAIT"),
    "done": ("lead", "A check succeeded. Return WAIT if unfinished, otherwise FINISHED.", "FINISHED"),
}


def sequence(arm):
    require(arm in ("light","full"), "unknown route")
    return ["intake"] + (["spec"] if arm == "full" else []) + [
        "red","implement","green","review","gate_b","ci","ci","done","done"]


class Model(Channel):
    def initialize(self):
        self.rpc("initialize", clientInfo=dict(name="pilot97", version="1"),
                 capabilities=dict(experimentalApi=True))
        self.rpc("initialized")
        account = self.rpc("account/read", refreshToken=False)["account"]
        require(account and account.get("type") == "chatgpt", "subscription login required")

    def prepare(self):
        instructions = "Return the requested short answer only. No quotes, punctuation or markdown."
        result = self.rpc("thread/start", ephemeral=True, isolatedDynamicTools=True,
                          dynamicTools=[], model=MODEL, modelProvider="pilot97",
                          allowProviderModelFallback=False, sandbox="read-only",
                          approvalPolicy="never", baseInstructions=instructions,
                          developerInstructions=instructions, environments=[], selectedCapabilityRoots=[])
        require(result.get("isolatedDynamicTools") is True and result["model"] == MODEL
                and result["modelProvider"] == "pilot97" and result["reasoningEffort"] == "medium"
                and result["serviceTier"] in (None, "default", "standard"), "unexpected configuration")
        return result["thread"]["id"]


class Route:
    def __init__(self, book, arm, model=None):
        book.check()
        self.plan = sequence(arm)
        self.prefix = "route97-" + arm + "-"
        require(book.data["rate"] == "subscription" and not book.data["pending"] and
                not any(k.startswith(self.prefix) for k in book.data["calls"]), "replay or wrong budget")
        self.arm, self.book, self.model = arm, book, model
        self.start = book.report()["tokens"]
        self.rows = []

    def step(self, action):
        book = self.book
        index = len(self.rows)
        book.check()
        if self.plan[index:index+1] != [action]:
            book.reject("wrong stage")
        role, prompt, expected = TASKS[action]
        key = self.prefix + str(index)
        try:
            if self.model:
                thread = self.model.prepare()
            book.reserve(key, 1, self.arm, role, MODEL, "standard", BOUND, BOUND)
            if self.model:
                turn, counts, answers = self.model.complete(thread, prompt)
            else:
                turn, counts, answers = key, (80,20,10), [expected]
            book.finish(key, turn, *counts)
            limits, at, off, identity = book.quota()
            subscription(limits, at, off, time.time())
            require(identity == book.data["account"], "account changed")
            book.check()
            require(answers == [expected], "unexpected answer at " + action)
            after = [w["used_percent"] for w in (limits["primary"], limits.get("secondary")) if w]
            self.rows.append(dict(stage=action, role=role, before=book.data["calls"][key]["quota"],
                                  after=after, usage=list(counts)))
            return answers[0]
        except BaseException:
            if not book.failed and not book.data["stop"]:
                book.halt("route step failed")
            raise

    def result(self):
        self.book.check()
        totals = self.book.report()
        tokens = sum(r["usage"][0]+r["usage"][2] for r in self.rows)
        require(len(self.rows) == len(self.plan) and not totals["pending"]
                and totals["tokens"] == self.start + tokens, "incomplete route")
        return dict(arm=self.arm, live=self.model is not None, model=MODEL, bound_each=BOUND,
                    stages=self.rows, start=self.start, route_tokens=tokens, **totals)


@contextmanager
def control(cli, tmp, live, boundary):
    if not live:
        source = OfflineSource(89)
        def read():
            if boundary and source.reads == 4:
                source.percent = 90
            return source()
        with Ledger.create(tmp / "budget", "subscription", quota=read) as book:
            yield book, None
        return
    root = Path.home().resolve() / ".deliver-pilot97-block1"
    env = {k: os.environ[k] for k in ("PATH","HOME","TMPDIR","CODEX_HOME") if k in os.environ}
    with launch(cli,tmp,env,PROVIDER) as proc:
        timer = threading.Timer(360, proc.kill)
        timer.start()
        try:
            model = Model(proc)
            with Ledger(root, quota=model.quota) as book:
                book.check()
                require(book.data["account"] and book.data["calls"]["steps97"]["receipt"],"missing baseline")
                model.initialize()
                yield book, model
        finally:
            timer.cancel()
            proc.kill()
            proc.communicate()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli",type=Path)
    parser.add_argument("arm",choices=["light","full"])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--live-confirmed-reload-off",action="store_true")
    group.add_argument("--boundary",action="store_true")
    args = parser.parse_args()
    cli = args.cli.resolve(strict=True)
    import isolated97 as iso
    import verify97
    require(sys.platform == "darwin" and iso.base.digest(cli) == PIN, "unsupported host")
    port = iso.base.PORT
    iso.base.check_candidate(json.loads((port / "final123/local.json").read_bytes()))
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp).resolve()
        suite = path / "suite"
        subprocess.run(["rustc","--edition","2021",port / "probe123.rs","-o",suite],check=True)
        with control(cli,path,args.live_confirmed_reload_off,args.boundary) as (book, model):
            route = Route(book,args.arm,model)
            capture = io.StringIO()
            try:
                with redirect_stdout(capture):
                    iso.run(cli,suite,"tests-first",False,args.arm,route_control=route)
            except Stop:
                if not args.boundary:
                    raise
                require(len(route.rows) == 2 and not capture.getvalue() and
                        book.data["stop"] == "subscription not verified" and not book.data["pending"]
                        and book.report()["tokens"] == 180, "unexpected stop")
                print(json.dumps(dict(arm=args.arm, blocked=route.plan[2], completed=2, **book.report())))
                return
            require(not args.boundary, "missed boundary")
            records = list(map(json.loads,capture.getvalue().splitlines()))
            if args.arm == "full":
                verify97.verify_full(records,verify97.load())
            else:
                verify97.verify_isolated(records,verify97.load(),single=True)
            print(json.dumps(dict(**route.result(), rollback=records[0], tests=records[-1]["isolated_tests"])))


if __name__ == "__main__":
    main()
