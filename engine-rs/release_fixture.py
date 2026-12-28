"""Public inputs for replay of 2.8 scenarios with the native release."""
import json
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


def codex_hooks(old, binary=None):
    cmd = (shlex.join([str(binary.resolve()), "chat-gate", "codex"])
           if NATIVE and binary else old)
    return dict(hooks=dict(UserPromptSubmit=[dict(hooks=[dict(type="command", command=cmd)])]))


def native_codex_env(root, binary):
    # The oracle and release use separate installations. Only registration
    # moves. The test binary still reads the same account session transcripts.
    env = os.environ.copy()
    if NATIVE and (root / ".codex/hooks.json").exists():
        target = root / "native-codex"
        target.mkdir(exist_ok=True)
        path = target / "hooks.json"
        if not path.exists():
            path.write_text(json.dumps(codex_hooks(None, binary)))
        env["CODEX_HOME"] = str(target)
    return env


def check_version(test, native, state, result, metric):
    expected = "3.0.0" if native else "2.8.0"
    for record in (state, metric):
        test.assertEqual(record.pop("plugin_version"), expected)
    if "plugin_version" in result:
        test.assertEqual(result.pop("plugin_version"), expected)


def project():
    return dict(test=[sys.executable, "-IB", str(Path(__file__).with_name("junit_script.py")), "test.py"],
                regression=dict(format="junit", id="test.py", path="test.py"))
