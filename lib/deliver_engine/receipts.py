"""Read the host's own user message, never a transcript supplied by the hook."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import pwd
import re

from .workspace import digest


def account_home():
    # Environment variables and the payload are both under the invoker's control.
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def _path(host, sid):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", sid):
        return None
    home = account_home()
    pattern = (f".codex/sessions/*/*/*/rollout-*-{sid}.jsonl" if host == "codex"
               else f".claude/projects/*/{sid}.jsonl")
    files = list(home.glob(pattern))
    if len(files) != 1:
        return None
    path = files[0]
    if path.resolve() != path or not path.is_file():
        return None
    st = path.stat()
    if st.st_uid != os.getuid() or st.st_mode & 0o022:
        return None
    return path


def _text(content, kind):
    if isinstance(content, str):
        return content
    if isinstance(content, list) and len(content) == 1 and content[0].get("type") == kind:
        return content[0].get("text", "")
    return ""


def _bindings(output, *, wrapped=False):
    """Read gate views only from host-recorded tool results."""
    for block in output if isinstance(output, list) else [output]:
        text = block.get("text") if isinstance(block, dict) else block
        if not isinstance(text, str) or "chat_binding" not in text:
            continue
        for line in text.splitlines():
            if "chat_binding" not in line:
                continue
            try:
                view = json.loads(line)
            except ValueError:
                continue
            if not isinstance(view, dict):
                continue
            if "chat_binding" in view:
                yield view["chat_binding"]
            elif (not wrapped and view.get("exit_code") == 0
                  and isinstance(view.get("chunk_id"), str) and isinstance(view.get("output"), str)):
                # Codex may log the entire exec_command result instead of stdout.
                yield from _bindings(view["output"], wrapped=True)


def _asked(content, questions):
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    for prompt in questions:
        question, choices = prompt.rsplit(" ", 1)
        options = choices.strip("()").split("/")
        for title in (question, f"**{question}**"):
            if lines[-3:] == [title, *options] or lines[-1:] == [f"{title} {choices}"]:
                return True
    return False


def _turn(row, host, sid, roots):
    if host == "codex":
        item = row.get("payload", {})
        if row.get("type") == "session_meta":
            if item.get("id") != sid or not Path(item["cwd"]).is_absolute():
                raise ValueError("invalid_session")
            return "session", item["cwd"] in roots
        if row.get("type") == "response_item":
            if item.get("type") in ("function_call_output", "custom_tool_call_output"):
                return "tool", item.get("output")
            if item.get("type") == "message":
                role = item.get("role")
                if role in ("assistant", "user"):
                    return role, _text(item["content"], "input_text" if role == "user" else "output_text")
    elif (row.get("sessionId") == sid
          and not row.get("isSidechain") and not row.get("isMeta")):
        role = row.get("type")
        if role in ("assistant", "user") and row["message"].get("role") == role:
            if row.get("cwd") not in roots:
                return "outside", role
            content = row["message"]["content"]
            if role == "user" and isinstance(content, list) and content and all(
                    block.get("type") == "tool_result" for block in content):
                return "tool", [part for block in content for part in (
                    block["content"] if isinstance(block["content"], list) else [block["content"]])]
            return role, _text(content, "text")
    return None, None


def message(s, sid, after, receipt=None):
    """Only the latest user turn may grant a decision. A recorded receipt can be rechecked later."""
    host = s["host"]
    if host not in ("codex", "claude"):
        return None
    try:
        path = _path(host, sid)
        if not path:
            return None
        roots = (s["main"], s["worktree"])
        start = datetime.fromisoformat(after.replace("Z", "+00:00"))
        from .decisions import chat_binding, prompts
        binding = chat_binding(s)
        questions = prompts(s).values()
        session_seen = local = host == "claude"
        offered = asked = False
        found = None
        with path.open() as stream:
            for line in stream:
                if not line.endswith("\n"):
                    break
                row = json.loads(line)
                role, content = _turn(row, host, sid, roots)
                if role == "session":
                    session_seen, local = True, content
                    continue
                if not session_seen or not role:
                    continue
                at = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
                if not start < at <= datetime.now(timezone.utc):
                    continue
                if role == "outside":
                    offered = asked = False
                    if content == "user" and receipt is None:
                        found = None
                    continue
                if role == "tool":
                    for value in _bindings(content):
                        offered, asked = value == binding, False
                    continue
                if role == "assistant":
                    asked = offered and _asked(content, questions)
                    continue
                # A plain reply belongs only to the immediately preceding question.
                # A later "next" cannot retroactively bind an earlier user message.
                eligible = asked
                in_scope = local or offered
                offered = asked = False
                if not in_scope:
                    if receipt is None:
                        found = None
                    continue
                text = content
                key = digest([host, sid, row["timestamp"], text])
                if receipt is not None and receipt != key:
                    continue
                found = (text.strip(), key, eligible)
        return found
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RuntimeError):
        return None
