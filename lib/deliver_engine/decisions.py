"""Bound chat replies. Only a host prompt hook can submit one through the adapter."""
import json
import os
from pathlib import Path
import re
import shlex
import sys

from . import core, publish, store
from .workspace import ROOT, digest, git

HOOK = ROOT / "hooks" / "chat-gate.py"
REPLY = re.compile(r"(да|нет|yes|no|approve|reject)(?:[ \t]+([0-9a-f]{6}))?", re.I)


def session(host):
    if host == "codex":
        return os.getenv("CODEX_THREAD_ID") or os.getenv("CODEX_SESSION_ID", "")
    return os.getenv("DELIVER_SESSION_ID", "")


def codex_command():
    return "python3 -I " + shlex.quote(str(HOOK)) + " codex"


def codex_config():
    return Path(os.getenv("CODEX_HOME") or Path.home() / ".codex") / "hooks.json"


def registered():
    try:
        data = json.loads(codex_config().read_text())
        return any(h.get("command") == codex_command() and h.get("type") == "command"
                   for group in data["hooks"]["UserPromptSubmit"] for h in group["hooks"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def _gate_fields(s):
    fields = [s[k] for k in ("flow_id", "revision", "step", "host", "session_id",
                                  "snapshot", "spec_hash", "contract_hash", "diff_base")]
    if s.get("plugin_version"):
        fields.append(s["config"])
    if s["step"] == "gate_b" and s["config"].get("auto_publish"):
        fields.append(publish.plan(s))
    return fields


def token(s):
    return digest(_gate_fields(s))[:6].upper()


def chat_binding(s):
    return digest([s["main"], s["worktree"], _gate_fields(s)])


def choices(s):
    if (s["mode"] != "enforce" or s["step"] not in core.GATES or not s["session_id"]
            or s["config"].get("terminal_only")
            or s["host"] not in ("claude", "codex")
            or (s["host"] == "codex" and not registered())):
        return None
    return {"approve": "да", "reject": "нет"}


def prompts(s):
    ru, en = {
        "gate_spike": ("Принять прототип?", "Approve the prototype?"),
        "gate_contract": ("Согласовать контракт?", "Approve the contract?"),
        "gate_a": ("Согласовать спецификацию?", "Approve the specification?"),
        "gate_b": ("Принять изменения?", "Approve the changes?"),
    }[s["step"]]
    if s["step"] == "gate_b" and s["config"].get("auto_publish"):
        ru, en = "Принять изменения и опубликовать их?", "Approve and publish the changes?"
    return {"ru": ru + " (да/нет)", "en": en + " (yes/no)"}


def matches(s, host, sid, code):
    return (s["mode"] == "enforce" and s["step"] in core.GATES
            and not s["config"].get("terminal_only") and s["host"] == host
            and s["session_id"] == sid and (not code or token(s) == code))


def handle(host, payload):
    if (host not in ("claude", "codex") or payload.get("hook_event_name") != "UserPromptSubmit"
            or payload.get("agent_id") or payload.get("attachments")):
        return
    match = REPLY.fullmatch((payload.get("prompt") or "").strip())
    if not match:
        return
    sid, cwd = payload.get("session_id"), payload.get("cwd")
    if not isinstance(sid, str) or not sid or not cwd or not Path(cwd).is_absolute():
        return
    kind = "approve" if match[1].casefold() in ("да", "yes", "approve") else "reject"
    code = (match[2] or "").upper()
    # Host sessions usually stay in the main checkout. Never use a prompt as a path.
    try:
        roots = git("worktree", "list", "--porcelain", "-z", cwd=cwd).split("\0")
    except ValueError:
        return  # Ordinary yes/no messages outside Git need no hook feedback.
    candidates = []
    for line in roots:
        if not line.startswith("worktree "):
            continue
        root = Path(line[9:])
        path = root / store.STATE
        if not path.is_file() or path.resolve() != path:
            continue
        try:
            state = json.loads(path.read_text())
            if state.get("version") == 2 and matches(state, host, sid, code):
                candidates.append(root)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    if len(candidates) != 1:
        return
    from . import cli
    from argparse import Namespace
    os.chdir(candidates[0])
    with store.lock():
        s = store.load(store.STATE)
        if not matches(s, host, sid, code):
            return
        args = Namespace(command="event", shadow=False, flow=s["flow_id"], rev=s["revision"],
                         type=kind, id="chat-" + str(s["revision"]), mr_id=None, observed=None)
        result = cli.update(args, chat=(host, sid, code))
    if result.get("auto_publish"):
        return ("Deliver: recorded approve for gate_b. Run deliver-engine next in the linked "
                "worktree, then deliver-engine ship --flow <flow_id> --rev <revision> to publish and wait for CI now.")
    return f"Deliver: recorded {kind} for {s['step']}. Read deliver-engine next. No publication was requested."


def main():
    try:
        message = handle(sys.argv[1], json.load(sys.stdin))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, IndexError, RuntimeError):
        message = ("Deliver: no verified transition. Read deliver-engine next. If still waiting for "
                   "this reply, run deliver-engine sync-chat after the host records the message.")
    if message:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                "additionalContext": message}}))


def witness(s, kind, sid, code, receipt=None):
    from . import receipts
    row = receipts.message(s, sid, s["journal"][-1]["at"], receipt)
    match = REPLY.fullmatch(row[0]) if row else None
    if (not match or (match[2] and match[2].upper() != token(s))
            or (not match[2] and not row[2])
            or (receipt is None and (match[2] or "").upper() != code) or
            (match[1].casefold() in ("да", "yes", "approve")) != (kind == "approve")):
        raise ValueError("host_message_not_verified")
    return row[1]


def verify_publication(s):
    """Reconstruct the approved gate and recheck the independent message before writes."""
    e = s["journal"][-1]["evidence"]
    if not e.get("receipt") or not e.get("decision_session"):
        return False
    gate = dict(s, journal=s["journal"][:-1], revision=s["revision"]-1,
                step="gate_b", session_id=e["decision_session"])
    try:
        return witness(gate, "approve", gate["session_id"], token(gate), e["receipt"]) == e["receipt"]
    except ValueError:
        return False


def sync(s):
    """Some hosts flush the submitted message only after UserPromptSubmit completes."""
    from . import receipts, cli
    from argparse import Namespace
    if not choices(s) or session(s["host"]) != s["session_id"]:
        raise ValueError("no_bound_chat_decision")
    row = receipts.message(s, s["session_id"], s["journal"][-1]["at"])
    match = REPLY.fullmatch(row[0]) if row else None
    if not match:
        raise ValueError("host_message_not_verified")
    kind = "approve" if match[1].casefold() in ("да", "yes", "approve") else "reject"
    args = Namespace(command="event", shadow=False, flow=s["flow_id"], rev=s["revision"],
                     type=kind, id="chat-" + str(s["revision"]), mr_id=None, observed=None)
    return cli.update(args, chat=(s["host"], s["session_id"], (match[2] or "").upper()))
