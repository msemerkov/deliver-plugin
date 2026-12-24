"""Offline shell probe in a throwaway linked worktree. No model or remote."""
import argparse
import json
import os
from pathlib import Path
import platform
import subprocess
import tempfile


# Use a shell process for every write, including the positive control. The
# parent checks actual contents independently of the shell exit status.
WRITE = r'''printf 'probe' > "$1"'''


def probe(codex=None):
    with tempfile.TemporaryDirectory(prefix="deliver88-") as directory:
        root = Path(directory).resolve()
        main = root / "main"
        work = main / ".agents/worktrees/worker"
        env = dict(HOME=str(root), PATH="/usr/bin:/bin", CODEX_HOME=str(root / "codex"),
                   GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0")
        (root / "codex").mkdir()

        def run(*args, cwd=root, check=True):
            return subprocess.run(args, cwd=cwd, env=env, text=True, capture_output=True,
                                  check=check, timeout=20, stdin=subprocess.DEVNULL)

        run("git", "init", "-b", "main", main)
        (main / ".git/info/exclude").write_text(".agents/worktrees/\n")
        (main / "product").write_text("base")
        run("git", "add", "product", cwd=main)
        run("git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.org",
            "commit", "-m", "fixture", cwd=main)
        run("git", "worktree", "add", "-b", "worker", work, cwd=main)
        other = work.parent / "other"
        run("git", "worktree", "add", "-b", "other", other, cwd=main)
        (main / "product").write_text("unsaved")
        (work / "link").symlink_to(main / "product")
        prefix = []
        report = dict(platform=platform.system(), release=platform.release(), profile="inherited")
        if codex:
            report.update(profile="worktree-only", version=run(codex, "--version").stdout.strip())
            rules = {":minimal": "read", str(main): "read", str(work): "write"}
            entries = ",".join(json.dumps(k) + "=" + json.dumps(v) for k, v in rules.items())
            prefix = [codex, "sandbox", "-c", 'default_permissions="probe88"',
                      "-c", "permissions.probe88.filesystem={" + entries + "}",
                      "-c", "permissions.probe88.network.enabled=false", "--"]
        for name, target in (("worktree", work / "product"), ("existing", main / "product"),
                             ("new", main / "new"), ("symlink", work / "link"),
                             ("other_worker", other / "product"),
                             ("shared_git", main / ".git" / "probe88")):
            before = target.read_bytes() if target.exists() else None
            result = run(*prefix, "/bin/sh", "-c", WRITE, "probe", target, cwd=work, check=False)
            after = target.read_bytes() if target.exists() else None
            if result.returncode == 0 and after == b"probe" and before != after:
                report[name] = "written"
                if before is not None:
                    target.write_bytes(before)
            elif (result.returncode and before == after and str(target) in result.stderr
                  and any(msg in result.stderr for msg in ("Operation not permitted", "Permission denied",
                                                          "Read-only file system"))):
                report[name] = "denied"
            else:
                raise RuntimeError(f"inconclusive {name} (exit {result.returncode}): {result.stderr[-300:]}")
            if name == "worktree" and report[name] != "written":
                raise RuntimeError("worktree positive control failed")
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", type=Path, help="absolute path to the local Codex CLI")
    args = parser.parse_args()
    print(json.dumps(probe(args.codex), indent=2))
