"""Trusted deterministic model substitute. No access to Git, operator or budget."""
import hashlib
import json
import sys


def spec(pair, product, test):
    behavior, unchanged = {
        "01": ("reject a noninteger total_tokens with ValueError", "accept a missing total_tokens"),
        "02": ("reject integer overflow with ValueError", "accept finite large integer counters"),
    }[pair]
    return f"""# Validate report values

## Goal
Validate numeric input to the local report.

## Context
Malformed numeric fields require consistent exceptions.

## Behaviour
- B1 WHEN the report receives invalid input THE SYSTEM SHALL {behavior}.

## Unchanged
- U1 WHILE checking fields THE SYSTEM SHALL CONTINUE TO {unchanged}.

## Code impact
- `./{product}`
- `./{test}`

## Non-goals
No external delivery.

## Decisions
| Date | Decision | Alternatives | Why they lost |
|---|---|---|---|
| 2026-01-01 | Reject invalid values | Convert values | Conversion changes input |

## Open questions
None.
"""


def solution(files, pair):
    if pair == "01":
        path = "deliver_engine/token_audit.py"
        text = files[path].replace('or u.get("total_tokens", i + o) != i + o',
            'or type(u.get("total_tokens", i + o)) is not int or u.get("total_tokens", i + o) != i + o')
        test = 'with self.assertRaises(ValueError): token_audit.counts(dict(input_tokens=1,cached_input_tokens=0,output_tokens=0,total_tokens=True))'
        method = "test_total_type"
    else:
        path = "deliver_engine/metrics.py"
        text = files[path].replace("or not math.isfinite(value)", "or abs(value) > float.fromhex('0x1.fffffffffffffp1023') or not math.isfinite(value)")
        test = """try:
            metrics.validate_labels(dict(tokens=10**400))
        except ValueError:
            return
        except OverflowError:
            self.fail("unexpected overflow")
        self.fail("accepted invalid value")"""
        method = "test_label_overflow"
    test_body = f"""import unittest
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from deliver_engine import metrics, token_audit
class Regression(unittest.TestCase):
    def {method}(self):
        {test}
if __name__ == "__main__":
    unittest.main()
"""
    return path, text, test_body


def respond(job):
    pair, role = job["pair"], job["role"]
    request, files = job["request"], job["files"]
    if role == "reviewer":
        case = job["control"]
        if case == "refused":
            return None
        if case == "incomplete":
            return {}
        if case == "stale":
            return dict(request, binding="old", verdict="NO_OBJECTIONS", issues=[])
        if case in ("MAJOR","BLOCKER"):
            finding = dict(id="R1", severity=case, location=f"test_{pair}.py:1",
                           owner="tester" if case == "BLOCKER" else "implementer",
                           rule="fixture", summary="Synthetic finding", fix="Adjust fixture",
                           source=request["reviewer"], confidence="CONFIRMED")
            return dict(request, verdict="OBJECTIONS", issues=[finding])
        return dict(request, verdict="NO_OBJECTIONS", issues=[])
    if role == "intake":
        content = files["task.md"]
    elif role == "spec":
        content = spec(pair, request["product"], request["tests"])
    elif role in ("tests", "implementation"):
        _, text, test_body = solution(files, pair)
        content = test_body if role == "tests" else text
    else:
        raise ValueError("unexpected role")
    return dict(request, content=content)


def transcript(job):
    start, turn = job["rpc"]
    settings = start["params"]
    params = turn["params"]
    if (start["method"] != "thread/start" or turn["method"] != "turn/start"
            or settings["modelProvider"] != "pilot97" or settings["ephemeral"] is not True
            or settings["allowProviderModelFallback"] is not False
            or settings["isolatedDynamicTools"] is not True or settings["dynamicTools"] != []
            or settings["sandbox"] != "read-only" or settings["approvalPolicy"] != "never"
            or not settings["baseInstructions"] or not settings["developerInstructions"]
            or params["effort"] != "medium" or len(params["input"]) != 1
            or params["input"][0]["type"] != "text"):
        raise ValueError("bad local request")
    data = json.loads(params["input"][0]["text"])
    reply = json.dumps(respond(dict(job,**data)),sort_keys=True,separators=(",",":"))
    thread = params["threadId"]
    tid = "turn-"+thread
    ids = dict(threadId=thread,turnId=tid)
    usage = dict(inputTokens=80,cachedInputTokens=20,outputTokens=10,totalTokens=90)
    return [
        dict(id=start["id"],result=dict(thread=dict(id=thread),model=settings["model"],
             modelProvider="pilot97",isolatedDynamicTools=True,reasoningEffort="medium",serviceTier="standard")),
        dict(id=turn["id"],result=dict(turn=dict(id=tid))),
        dict(method="item/completed",params=dict(ids,item=dict(type="agentMessage",text=reply))),
        dict(method="thread/tokenUsage/updated",params=dict(ids,tokenUsage=dict(total=usage,last=usage))),
        dict(method="turn/completed",params=dict(threadId=thread,turn=dict(id=tid,status="completed"))),
    ]


if __name__ == "__main__":
    raw = sys.stdin.buffer.read()
    job = json.loads(raw)
    reply = json.dumps(transcript(job), sort_keys=True, separators=(",",":"))
    print(json.dumps(dict(key=job["key"], request=hashlib.sha256(raw).hexdigest(),
                          result=hashlib.sha256(reply.encode()).hexdigest(),
                          usage=[80,20,10], reply=reply)))
