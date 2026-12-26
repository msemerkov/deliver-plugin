"""Public inputs for replay of 2.8 scenarios with the native release."""
import os
from pathlib import Path
import shlex
import sys

NATIVE = os.environ.get("RELEASE_CONTRACT") == "1"


def usage(data, tool):
    old = f"Usage: {tool}.sh ".encode()
    if NATIVE and data.startswith(old):
        return f"Usage: deliver-engine {tool} ".encode() + data[len(old):]
    return data


def codex_hooks(old, binary):
    hooks = [dict(type="command", command=old)]
    if NATIVE:
        hooks.append(dict(type="command", command=shlex.join(
            [str(binary.resolve()), "chat-gate", "codex"])))
    return dict(hooks=dict(UserPromptSubmit=[dict(hooks=hooks)]))


def project():
    return dict(test=[sys.executable, "-IB", str(Path(__file__).with_name("junit_script.py")), "test.py"],
                regression=dict(format="junit", id="test.py", path="test.py"))
