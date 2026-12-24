"""Run generated Python only inside the host experiment sandbox (macOS)."""
import json
import os
import stat
from pathlib import Path
import subprocess
import sys
import tempfile


def isolated(root, args, *, tests=False, plugin=False, runner=None, report=None, replace=False):
    if sys.platform != "darwin":
        raise RuntimeError("host grading requires macOS sandbox-exec")
    root = root.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        scratch = Path(tmp).resolve()
        # /usr/bin/git can dispatch to a versioned Xcode outside the read roots.
        tools = "/opt/homebrew/opt/git/bin:/Library/Developer/CommandLineTools/usr/bin"
        env = dict(PATH=f"{Path(sys.executable).parent}:{tools}:/usr/bin:/bin", HOME=str(scratch),
                   TMPDIR=str(scratch), GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file",
                   GIT_TERMINAL_PROMPT="0", PYTHONDONTWRITEBYTECODE="1")
        profile = """(version 1)
(deny default)
(import "dyld-support.sb")
(deny network*)
(allow file-map-executable process-exec process-fork sysctl-read file-read-metadata)
(allow file-read* (subpath "/usr") (subpath "/bin") (subpath "/System/Library")
 (subpath "/Library/Frameworks/Python.framework") (subpath "/Library/Developer")
 (subpath "/Applications/Xcode.app") (subpath "/opt/homebrew")
 (literal "/private/etc/localtime") (literal "/dev/urandom"))
(allow file-read* file-write* (literal "/dev/null") (subpath (param "TMP")))
"""
        profile += f'(allow file-read* (literal {json.dumps(str(root))}))\n'
        extras = ("hooks", "scripts", "skills", "agents", "schemas") if plugin else ()
        for part in ("tests", "lib", "bin", *extras):
            path = root/part
            if path.is_symlink():
                raise ValueError("redirected input")
            profile += f'(allow file-read* (subpath {json.dumps(str(path))}))\n'
        if runner:
            for path in (runner, runner.with_name("baseline.xml")):
                profile += f'(allow file-read* (literal {json.dumps(str(path))}))\n'
            env.update({key: os.environ[key] for key in
                        ("DELIVER_TEST_PHASE", "DELIVER_TEST_ID", "DELIVER_TEST_PATH") if key in os.environ})
            output = scratch/"report.xml"
            env["DELIVER_TEST_REPORT"] = str(output)
        result = subprocess.run(["/usr/bin/sandbox-exec", "-D", f"TMP={scratch}", "-p", profile,
                                 sys.executable, "-IB", *args], cwd=root/"tests/engine" if tests else root,
                                env=env, stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=60)
        if runner and result.returncode in (0, 1):
            # Exit 1 without a report is a broken run, never assertion evidence.
            fd = os.open(output, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as source:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("redirected test report")
                if replace and report.is_file() and not report.is_symlink():
                    # Legacy unphased runners reuse one output path. Replace
                    # atomically without following links or truncating aliases.
                    with tempfile.TemporaryDirectory(dir=report.parent) as staging:
                        staged = Path(staging)/"result.xml"
                        staged.write_bytes(source.read())
                        staged.replace(report)
                else:
                    with report.open("xb") as dest:
                        dest.write(source.read())
        return result
