"""Run an agent test in a fresh read-only copy with no Git, secrets or inherited FDs."""
from pathlib import Path
import hashlib
import json
import os
import subprocess
import sys
import tempfile

from batch97 import snapshot, validate


def command(root, args):
    if sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file():
        raise RuntimeError("macOS isolation required")
    runtime = Path(sys.base_prefix).resolve()
    python = (runtime / "Resources/Python.app/Contents/MacOS/Python").resolve(strict=True)
    trusted = ("/Library/Frameworks/Python.framework/Versions", "/opt/homebrew/Cellar/python@3.13")
    if not any(runtime.is_relative_to(root) for root in trusted) or not python.is_relative_to(runtime):
        raise RuntimeError("requires standalone framework Python")
    return ["/usr/bin/sandbox-exec", "-D", f"FILES={root}", "-D", f"PY={python}",
               "-D", f"RUNTIME={runtime}", "-f", Path(__file__).with_suffix(".sb"),
               python, "-ISB", *args]


def run(files, test, timeout=8):
    validate(n for n, _ in files)
    if test not in dict(files) or dict(files)[test] is None:
        raise ValueError("missing test")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        for name, data in files:
            if data is not None:
                dest = root / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
        if snapshot(root, dict(files)) != files:
            raise ValueError("test copy mismatch")
        guarded = test in {"target.py","oracle.py","checks.py","test_01.py","test_02.py"}
        if test == "target.py":
            manifest = Path(__file__).with_name("block1")/"manifest.json"
            if hashlib.sha256(dict(files)[test]).hexdigest() != json.loads(manifest.read_bytes())["target"]:
                raise ValueError("unverified target helper")
        args = ["-c",Path(__file__).with_name("completion97.py").read_text(),test] if guarded else [test]
        cmd = command(root, args)
        def execute(output):
            return subprocess.run(cmd, cwd=root, env={}, close_fds=True, timeout=timeout,
                                  stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL)

        if guarded:
            # One marker plus one overflow byte. Never buffer arbitrary child output.
            read_fd, write_fd = os.pipe()
            with os.fdopen(read_fd, "rb", buffering=0) as reader:
                with os.fdopen(write_fd, "wb", buffering=0) as writer:
                    proc = execute(writer)
                os.set_blocking(read_fd, False)
                marker = reader.read(6)
            if proc.returncode == 0:
                if marker == b"green":
                    return 0
                if test == "target.py" and marker == b"red":
                    return 42
            raise RuntimeError(f"unconfirmed {test} completion ({proc.returncode})")
        proc = execute(subprocess.DEVNULL)
        if proc.returncode not in (0, 42):
            raise RuntimeError(f"isolated test failed ({proc.returncode})")
        return proc.returncode
