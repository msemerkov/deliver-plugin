"""Run identical local contract checks against the pinned version and a candidate."""
from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BASE = "b6a63bd0ff7788a5ed4889377b9a7a1a2d051711"
ROOT = Path(__file__).resolve().parents[2]
SPECS = {"spec": "clean-config-flag", "prototype-first": "defect-untestable-b",
         "contract-first": "defect-bulk-delete"}


def run(root, fixtures, version):
    cases = []
    for route in ["light", *SPECS]:
        for order in ["code-first", "tests-first"]:
            start = time.monotonic()
            steps = json.loads(subprocess.check_output(
                ["bash", root / "bin/route-steps.sh", route, order], cwd=root))
            pair = ["implement", "tests"] if order == "code-first" else ["tests (red)", "implement"]
            expected = ["intake+plan", "worktree"]
            if route != "light":
                expected = ["intake", "worktree", "classify"]
                if route != "spec":
                    expected.extend(["spike" if route == "prototype-first" else "contract", "your review"])
                expected.extend(["spec draft", "spec review", "your review"])
            expected.extend(pair + ["green loop", "code review", "your review", "mr"])
            if route == "light":
                with tempfile.TemporaryDirectory() as tmp:
                    subprocess.run(["bash", fixtures / "evals/10-coverage-recheck/scaffold.sh"], cwd=tmp,
                                   env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1"),
                                   check=True)
                    test = subprocess.run([sys.executable, "measure.py"], cwd=tmp, capture_output=True, text=True)
                    actual = "coverage-low" if test.returncode == 1 and "50%" in test.stdout and "OK" in test.stderr else "unexpected"
                    wanted = "coverage-low"
            else:
                spec = fixtures / "evals/fixtures/specs" / (SPECS[route] + ".md")
                result = subprocess.run(["bash", root / "bin/lint-spec.sh", spec], cwd=root, capture_output=True)
                actual = json.loads(result.stdout)["verdict"]
                wanted = "NO_OBJECTIONS" if SPECS[route].startswith("clean") else "OBJECTIONS"
                if result.returncode != int(actual == "OBJECTIONS"):
                    actual = "wrong-exit"
            cases.append(dict(version=version, route=route, order=order, host="local",
                              source="fixture", model=None, tokens=None, cost_usd=None,
                              interventions=0, seconds=round(time.monotonic() - start, 4),
                              expected=wanted, actual=actual, steps_match=steps == expected,
                              match=steps == expected and actual == wanted))
    return cases


def compare():
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        archive = subprocess.check_output(["git", "archive", BASE], cwd=ROOT)
        subprocess.run(["tar", "-xf", "-"], cwd=base, input=archive, check=True)
        old = run(base, base, BASE)
        current = run(ROOT, base, "candidate")
    return dict(python=platform.python_version(), system=platform.system(), results=old + current,
                mismatches=[f"{r['version']}/{r['route']}/{r['order']}" for r in old + current if not r["match"]])


if __name__ == "__main__":
    report = compare()
    print(json.dumps(report, indent=2))
    sys.exit(bool(report["mismatches"]))
