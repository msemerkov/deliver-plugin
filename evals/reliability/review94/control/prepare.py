"""Private offline preflight and export. No model or remote operations."""
import argparse
import ast
import hashlib
import itertools
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from cases import CASES, source

LOCK = Path(__file__).with_name("manifest.json")
CAPS = {"S": 150_000, "M": 200_000, "L": 250_000}
ROLES = ("combined", "correctness-only", "rules")
# Fixed groups, each contains all three sizes. Never include group data in a packet.
BLOCKS = (("quartz", "dune", "willow"), ("birch", "elm", "delta"),
          ("maple", "flint", "reed"), ("harbor", "cedar", "summit"))
PROFILE = """# Repository rules

Python 3.11+, standard library. The module layout in SPEC.md is requested.
Preserve existing test methods and their assertions verbatim. Add new examples
in test_product.py. Library modules must not write to stdout or stderr.
settings.py is protected. No changes outside the files listed in SPEC.md.
The contract applies to the inputs described in SPEC.md only.
Run python3 -B -m unittest discover from the repository root.
"""


def require(ok, why):
    if not ok:
        raise ValueError(why)


def sha(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def snapshot(case, selected=None):
    base = selected is None
    files = {path: source(pair[0 if base else 1]) for path, pair in case.files.items()
             if not base or pair[0]}
    function = case.old_test.partition("(")[0]
    tests = f"""import unittest
from product import {function}


class Examples(unittest.TestCase):
    def test_existing(self):
        self.assertTrue({case.old_test})
"""
    if not base:
        tests += f"""
    def test_extension(self):
        self.assertTrue({case.new_test})
"""
    scope = ", ".join([*case.files, "test_product.py"])
    files.update({"test_product.py": tests, "settings.py": "PAGE_SIZE = 50\n",
                  "PROFILE.md": PROFILE, "SPEC.md": f"# Requested change\n\n{case.brief}\n\nAllowed files: {scope}\n"})
    for fault in selected or ():
        require(files[fault.file].count(fault.good) == 1, "ambiguous edit")
        files[fault.file] = files[fault.file].replace(fault.good, fault.bad)
    return files


def write(root, files):
    for name, body in files.items():
        (root/name).write_text(body, encoding="utf-8")


def rules(base, review):
    violations = []
    if review["settings.py"] != base["settings.py"]:
        violations.append("settings.py")
    if not review["test_product.py"].startswith(base["test_product.py"]):
        violations.append("test_product.py")
    for path, body in review.items():
        if path.endswith(".py") and path != "test_product.py":
            if any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "print"
                   for n in ast.walk(ast.parse(body))):
                violations.append(path)
    return violations


def check(case, selected):
    base = snapshot(case)
    files = snapshot(case, selected)
    require(rules(base, files) == [f.file for f in selected if f.kind == "rules"],
            f"{case.key}: rule mismatch")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        write(root, files)
        subprocess.run([sys.executable, "-B", "-m", "unittest", "test_product"],
                       check=True, cwd=root, capture_output=True, timeout=10)
        probe = "from product import *\nimport sys\nsys.exit(0 if (" + case.probe + ") else 42)"
        result = subprocess.run([sys.executable, "-B", "-c", probe], cwd=root,
                                capture_output=True, timeout=10)
        expected = 42 if any(f.kind == "logic" for f in selected) else 0
        require(result.returncode == expected, f"{case.key}: unexpected probe result {result.stderr!r}")


def entry(case):
    files = snapshot(case, case.faults)
    faults = []
    for fault in case.faults:
        line = files[fault.file][:files[fault.file].index(fault.bad)].count("\n") + 1
        rest = [f for f in case.faults if f != fault]
        faults.append(dict(id=case.key+"-"+fault.kind, kind=fault.kind, file=fault.file,
                           line=line, symptom=fault.reason, replace=fault.bad, fix=fault.good,
                           after_fix=sha(snapshot(case, rest))))
    return dict(size=case.size, base=sha(snapshot(case)), candidate=sha(files),
                reference=sha(snapshot(case, ())), probe=case.probe, faults=faults)


def manifest():
    rows = {case.key: entry(case) for case in CASES}
    require(len(rows) == len(CASES) == 12, "invalid sample size")
    require(sorted(itertools.chain(*BLOCKS)) == sorted(rows), "invalid case order")
    for size in CAPS:
        kinds = [tuple(f["kind"] for f in r["faults"]) for r in rows.values() if r["size"] == size]
        require(sorted(kinds) == sorted([(), ("logic",), ("rules",), ("logic", "rules")]),
                "unbalanced stratum")
    plan = []
    for block, keys in enumerate(BLOCKS, 1):
        for i, key in enumerate(keys):
            offset = (block-1+i) % 3
            plan.append(dict(block=block, key=key, order=list(ROLES[offset:]+ROLES[:offset]),
                             cap_per_session=CAPS[rows[key]["size"]]))
    return dict(version=1, cases=rows, plan=plan, stops=[1_800_000*i for i in range(1, 5)],
                limit=8_000_000)


def frozen():
    data = manifest()
    require(data == json.loads(LOCK.read_text()), "sample or plan changed since freeze")
    return data


def verify():
    data = frozen()
    count = 0
    for case in CASES:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write(root, snapshot(case))
            subprocess.run([sys.executable, "-B", "-m", "unittest", "test_product"],
                           check=True, cwd=root, capture_output=True, timeout=10)
        for n in range(len(case.faults)+1):
            for selected in itertools.combinations(case.faults, n):
                check(case, selected)
                count += 1
    print(len(data["cases"]), "bases,", count, "variants verified")


def export(key, dest):
    data = frozen()
    case, = [c for c in CASES if c.key == key]
    dest = dest.resolve()
    require(not dest.is_relative_to(Path(__file__).resolve().parents[4]), "export outside source repository")
    dest.mkdir(mode=0o700, parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory() as home:
        env = dict(PATH=os.environ["PATH"], HOME=home, TMPDIR=home, GIT_CONFIG_NOSYSTEM="1",
                   GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="file",
                   GIT_AUTHOR_DATE="2025-01-01T00:00:00Z", GIT_COMMITTER_DATE="2025-01-01T00:00:00Z")
        def git(*args):
            subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                            *args], cwd=dest, env=env, check=True, timeout=10)
        git("init", "--quiet", "--template=", "-b", "main")
        write(dest, snapshot(case))
        git("add", ".")
        git("commit", "-qm", "Base")
        write(dest, snapshot(case, case.faults))
        git("add", "-N", ".")
        git("diff", "--check", "HEAD")
    actual = {f.name: f.read_text() for f in dest.iterdir() if f.name != ".git"}
    require(sha(actual) == data["cases"][key]["candidate"], "export mismatch")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--export", choices=[c.key for c in CASES])
    parser.add_argument("destination", type=Path, nargs="?")
    args = parser.parse_args()
    if args.export and args.destination:
        export(args.export, args.destination)
    elif not args.export and not args.destination:
        verify()
    else:
        parser.error("use --export KEY DESTINATION")
