"""One fixed, tool-free subscription probe. Never accepts project material."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from budget97 import Ledger, MODEL, Stop, subscription
from quota97 import observation, PIN

KEY = "probe97"
RATE = "account/rateLimits/read"


def require(ok, reason):
    if not ok:
        raise Stop(reason)


class Channel:
    def __init__(self, process):
        self.proc = process
        self.seq = 0
        self.events = []

    def read(self):
        line = self.proc.stdout.readline()
        require(line, "CLI closed or timed out")
        msg = json.loads(line)
        require(not ("id" in msg and "method" in msg), "unexpected server request")
        return msg

    def rpc(self, method, **params):
        self.seq += 1
        msg = dict(method=method, params=params)
        if method != "initialized":
            msg["id"] = self.seq
        print(json.dumps(msg), file=self.proc.stdin, flush=True)
        if "id" in msg:
            while True:
                item = self.read()
                if "id" in item:
                    require(item["id"] == self.seq and "result" in item,
                            method + " failed " + str(item.get("error", {}).get("code")))
                    return item["result"]
                self.events.append(item)

    def quota(self):
        start = time.time()
        return observation(self.rpc(RATE, excludeResetCreditDetails=True), start, True)

    def start(self):
        self.rpc("initialize", clientInfo=dict(name="pilot97", version="1"),
                 capabilities=dict(experimentalApi=True))
        self.rpc("initialized")
        account = self.rpc("account/read", refreshToken=False)["account"]
        require(account and account.get("type") == "chatgpt", "ChatGPT login required")
        result = self.rpc("thread/start", ephemeral=True, isolatedDynamicTools=True,
                          dynamicTools=[], model=MODEL, modelProvider="openai",
                          allowProviderModelFallback=False, sandbox="read-only",
                          approvalPolicy="never", baseInstructions="Reply exactly OK.",
                          developerInstructions="Return only OK.",
                          environments=[], selectedCapabilityRoots=[])
        require(result.get("isolatedDynamicTools") is True, "tools not isolated")
        require(result["model"] == MODEL and result["modelProvider"] == "openai"
                and result["serviceTier"] in (None, "default", "standard")
                and result["reasoningEffort"] == "medium", "unexpected model settings")
        return result["thread"]["id"]

    def turn(self, thread):
        turn, usage, answers = self.complete(thread, "Reply exactly OK.")
        require(answers == ["OK"], "unexpected reply")
        return turn, usage

    def complete(self, thread, prompt):
        self.events.clear()
        result = self.rpc("turn/start", threadId=thread, effort="medium",
                          input=[dict(type="text", text=prompt, text_elements=[])])
        turn = result["turn"]["id"]
        receipts, answers = [], []
        while True:
            msg = self.events.pop(0) if self.events else self.read()
            kind, p = msg.get("method"), msg.get("params", {})
            require(kind not in ("error", "model/rerouted"), "turn error or reroute")
            if kind in ("thread/tokenUsage/updated", "item/completed", "turn/completed"):
                require(p["threadId"] == thread and p.get("turnId", p.get("turn", {}).get("id")) == turn,
                        "foreign receipt")
                if kind == "turn/completed":
                    require(p["turn"]["status"] == "completed", "turn incomplete")
                    break
                if kind == "thread/tokenUsage/updated":
                    receipts.append(p["tokenUsage"])
                else:
                    item = p["item"]
                    require(item["type"] in ("userMessage", "agentMessage", "reasoning"), "unexpected tool")
                    if item["type"] == "agentMessage":
                        answers.append(item["text"].strip())
        return turn, receipt(receipts), answers


def receipt(rows):
    require(len(rows) == 1 and rows[0]["total"] == rows[0]["last"], "ambiguous usage")
    row = rows[0]["total"]
    i, c, o = row["inputTokens"], row["cachedInputTokens"], row["outputTokens"]
    require(i > 0 and o > 0 and i+o == row["totalTokens"] and not row.get("cacheWriteInputTokens"),
            "unknown usage")
    return i, c, o


def probe(channel, book):
    require(book.data["rate"] == "subscription" and KEY not in book.data["calls"], "wrong ledger or replay")
    thread = channel.start()
    book.reserve(KEY, 1, "management", "probe", MODEL, "standard", 100000, 90000)
    try:
        turn, usage = channel.turn(thread)
        book.finish(KEY, turn, *usage)
        limits, at, off, identity = channel.quota()
        subscription(limits, at, off, time.time())
        require(identity == book.data["account"], "account changed")
    except Exception:
        if not book.failed and not book.data["stop"]:
            book.halt("probe incomplete or quota unavailable")
        raise
    return dict(model=MODEL, before=book.data["calls"][KEY]["quota"],
                after=[w["used_percent"] for w in (limits["primary"], limits.get("secondary")) if w],
                input=usage[0], cached=usage[1], output=usage[2], **book.report())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", type=Path)
    parser.add_argument("--operator-confirmed-reload-off", action="store_true", required=True)
    args = parser.parse_args()
    cli = args.cli.resolve(strict=True)
    with cli.open("rb") as f:
        require(hashlib.file_digest(f, "sha256").hexdigest() == PIN, "unverified CLI")
    root = Path.home().resolve() / ".deliver-pilot97-block1"
    env = {k: os.environ[k] for k in ("PATH","HOME","TMPDIR","CODEX_HOME") if k in os.environ}
    with tempfile.TemporaryDirectory() as tmp, subprocess.Popen(
            [cli, "app-server", "--forced-login-method", "chatgpt", "-c", "features.hooks=false"],
            cwd=tmp, env=env, stdin=-1, stdout=-1, stderr=subprocess.DEVNULL, text=True) as proc:
        timer = threading.Timer(90, proc.kill)
        timer.start()
        try:
            channel = Channel(proc)
            with (Ledger(root, quota=channel.quota) if root.exists() else
                  Ledger.create(root, "subscription", quota=channel.quota)) as book:
                print(json.dumps(probe(channel, book)))
        finally:
            timer.cancel()
            proc.kill()
            proc.communicate()


if __name__ == "__main__":
    main()
