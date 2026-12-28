"""Reproducible, offline pilot project. No remotes, client sessions or pushes."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "block1"
ROOT = HERE.parents[2]
BASE = "72239d5831256c8a9e9bacc83c49cdbfcff894c4"
FILES = ["__init__", "atomic", "measurement", "metrics", "token_audit"]
PAIRS = {"01": ("token_audit", ["light", "full"]), "02": ("metrics", ["full", "light"])}


def git(root, *args):
    env = dict(PATH=os.environ["PATH"], HOME=str(root), GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="file", LC_ALL="C")
    for role in ("AUTHOR", "COMMITTER"):
        env["GIT_"+role+"_NAME"] = "Pilot 97"
        env["GIT_"+role+"_EMAIL"] = "fixture@example.invalid"
        env["GIT_"+role+"_DATE"] = "2026-01-01T00:00:00+0000"
    return subprocess.check_output(["git", "-C", root, *args], env=env)


def install(root):
    root.mkdir(mode=0o700)
    files = {f"deliver_engine/{m}.py": git(ROOT, "show", f"{BASE}:lib/deliver_engine/{m}.py") for m in FILES}
    files["checks.py"] = (SOURCE / "checks.py").read_bytes()
    files[".github/workflows/pilot97.yml"] = (SOURCE / "workflow.txt").read_bytes()
    for path, data in files.items():
        dest = root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        dest.chmod(0o644)
    git(root, "init", "--template=", "-q", "-b", "main")
    git(root, "add", "--", *files)
    git(root, "commit", "-qm", "Frozen input for pilot 97")
    return git(root, "rev-parse", "HEAD").decode().strip()


def manifest(root):
    sha = install(root)
    def digest(name):
        return hashlib.sha256((SOURCE / name).read_bytes()).hexdigest()
    pairs = [dict(id=i, order=order, task_sha256=digest(i+".md"), product=f"deliver_engine/{module}.py",
                  tests=f"test_{i}.py", branch=f"pilot97/{i}-light",
                  rollback="gate_b" if i=="01" else "ci") for i, (module, order) in PAIRS.items()]
    return dict(source=BASE, base=sha, target=digest("target.py"), oracle=digest("accept.py"), check="pilot97-check", pairs=pairs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    pinned = json.loads((SOURCE / "manifest.json").read_bytes())
    if manifest(args.destination) != pinned:
        raise SystemExit("frozen inputs differ, do not use checkout")
    print(pinned["base"])


if __name__ == "__main__":
    main()
