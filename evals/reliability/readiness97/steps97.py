"""One fixed two-inference turn with one inert dynamic tool, no project access."""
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
from live97 import Channel, Ledger, MODEL, PIN, Stop, require, subscription

TOOL = "read_sample"
PROMPT = "Call read_sample once with no arguments, then return only the exact text it returns."
KEY = "steps97"
PROVIDER = 'model_providers.pilot97={name="OpenAI",wire_api="responses",requires_openai_auth=true,request_max_retries=0,stream_max_retries=0,supports_websockets=false}'


class Agent(Channel):
    def read(self):
        line = self.proc.stdout.readline()
        require(line, "CLI closed or timed out")
        msg = json.loads(line)
        if "id" in msg and "method" in msg:
            require(msg["method"] == "item/tool/call", "unexpected server request")
        return msg

    def setup(self, offline=False):
        self.rpc("initialize", clientInfo=dict(name="pilot97", version="1"),
                 capabilities=dict(experimentalApi=True))
        self.rpc("initialized")
        if not offline:
            account = self.rpc("account/read", refreshToken=False)["account"]
            require(account and account.get("type") == "chatgpt", "ChatGPT login required")
        tool = dict(type="function", name=TOOL, description="Read a fixed sample string.",
                    inputSchema=dict(type="object", properties={}, additionalProperties=False))
        result = self.rpc("thread/start", ephemeral=True, isolatedDynamicTools=True,
                          dynamicTools=[tool], model=MODEL, modelProvider="pilot97",
                          allowProviderModelFallback=False, sandbox="read-only",
                          approvalPolicy="never", baseInstructions=PROMPT, developerInstructions=PROMPT,
                          environments=[], selectedCapabilityRoots=[])
        require(result.get("isolatedDynamicTools") is True and result["model"] == MODEL
                and result["modelProvider"] == "pilot97" and result["reasoningEffort"] == "medium"
                and result["serviceTier"] in (None, "default", "standard"), "unexpected configuration")
        return result["thread"]["id"]

    def reply(self, request):
        result = dict(success=True, contentItems=[dict(type="inputText", text="P97OK")])
        print(json.dumps(dict(id=request["id"], result=result)), file=self.proc.stdin, flush=True)


def validate(usage, previous):
    last, total = usage["last"], usage["total"]
    for k in ("inputTokens", "cachedInputTokens", "outputTokens", "totalTokens"):
        require(type(last[k]) is int and type(total[k]) is int and last[k] >= 0 and
                last[k]+previous.get(k, 0) == total[k], "ambiguous usage")
    i, c, o = last["inputTokens"], last["cachedInputTokens"], last["outputTokens"]
    require(i >= c and i > 0 and o > 0 and i+o == last["totalTokens"]
            and not last.get("cacheWriteInputTokens") and not total.get("cacheWriteInputTokens"),
            "invalid receipt")
    return total


def run(agent, book, thread):
    book.check()
    require(book.data["rate"] == "subscription" and KEY not in book.data["calls"],
            "wrong ledger or replay")

    # Codex withholds the first usage event until we release the tool.
    # Reserve both inferences as one turn and keep that reservation across the pause.
    book.reserve(KEY, 1, "management", "probe", MODEL, "standard", 100000, 90000)
    checks = [book.data["calls"][KEY]["quota"]]
    try:
        agent.events.clear()
        started = agent.rpc("turn/start", threadId=thread, effort="medium",
                            input=[dict(type="text", text=PROMPT, text_elements=[])])
        turn = started["turn"]["id"]
        request, sent, previous, rows, answers = None, False, {}, [], []
        while True:
            msg = agent.events.pop(0) if agent.events else agent.read()
            kind, p = msg.get("method"), msg.get("params", {})
            if kind == "error":
                error = p.get("error", {})
                info = error.get("codexErrorInfo")
                if isinstance(info, dict):
                    info = list(info)
                raise Stop(f"turn error or retry: {info}, retry={p.get('willRetry')}")
            require(kind not in ("model/rerouted", "thread/compacted"), "unexpected reroute")
            if kind not in ("item/tool/call", "thread/tokenUsage/updated", "item/completed", "turn/completed"):
                continue
            require(p["threadId"] == thread and p.get("turnId", p.get("turn", {}).get("id")) == turn,
                    "foreign event")
            if kind == "item/tool/call":
                require(request is None and p["tool"] == TOOL and p["arguments"] == {}
                        and not p.get("namespace") and "id" in msg, "unexpected tool request")
                request = msg
            elif kind == "thread/tokenUsage/updated":
                require(len(rows) <= int(sent), "unsolicited receipt")
                previous = validate(p["tokenUsage"], previous)
                rows.append(p["tokenUsage"]["last"])
            elif kind == "item/completed":
                item = p["item"]
                require(item["type"] in ("userMessage", "agentMessage", "reasoning", "dynamicToolCall"),
                        "unexpected item")
                if item["type"] == "agentMessage":
                    answers.append(item["text"].strip())
            else:
                require(p["turn"]["status"] == "completed" and sent and len(rows) == 2
                        and answers == ["P97OK"], "incomplete turn")
                break
            if request and not sent:
                limits, at, off, identity = book.quota()
                subscription(limits, at, off, time.time())
                require(identity == book.data["account"], "account changed")
                book.check()
                checks.append([w["used_percent"] for w in (limits["primary"], limits.get("secondary")) if w])
                agent.reply(request)
                sent = True
        book.finish(KEY, turn, previous["inputTokens"], previous["cachedInputTokens"], previous["outputTokens"])
        limits, at, off, identity = book.quota()
        subscription(limits, at, off, time.time())
        require(identity == book.data["account"], "account changed")
        book.check()
        return dict(model=MODEL, checks=checks,
                    after=[w["used_percent"] for w in (limits["primary"], limits.get("secondary")) if w],
                    receipts=[[r["inputTokens"],r["cachedInputTokens"],r["outputTokens"]] for r in rows], turn_tokens=previous["totalTokens"], **book.report())
    except BaseException:
        if not book.failed and not book.data["stop"]:
            book.halt("unresolved agent turn")
        raise


def launch(cli, directory, env, config, offline=False):
    cmd = [cli, "app-server", "-c", "features.hooks=false", "-c", config,
           "-c", 'model_provider="pilot97"', "-c", 'model_reasoning_effort="medium"']
    if not offline:
        cmd.extend(["--forced-login-method", "chatgpt"])
    return subprocess.Popen(cmd, cwd=directory, env=env, stdin=-1, stdout=-1,
                            stderr=subprocess.DEVNULL, text=True)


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
    with tempfile.TemporaryDirectory() as tmp, launch(cli, tmp, env, PROVIDER) as proc:
        timer = threading.Timer(90, proc.kill)
        timer.start()
        try:
            agent = Agent(proc)
            with Ledger(root, quota=agent.quota) as book:
                require(book.data["account"] and book.data["calls"]["probe97"]["receipt"], "missing baseline")
                print(json.dumps(run(agent, book, agent.setup())))
        finally:
            timer.cancel()
            proc.kill()
            proc.communicate()


if __name__ == "__main__":
    main()
