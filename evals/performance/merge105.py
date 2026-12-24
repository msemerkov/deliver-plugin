"""Offline comparison against the archived 2.7.0 merge command."""
from collections import Counter
import json
import os
from pathlib import Path
import platform
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

from bench import ROOT, require, summary

sys.path.insert(0, str(ROOT / "lib"))
from deliver_engine import checks, workspace

COMMAND = "bin/merge-review-reports.sh"
OUT = Path("nested folder/result.json")
STATE = dict(step="review", config={}, flow_id="fixture", revision=3, snapshot="a"*64,
             diff_base="b"*40, spec_hash="c"*64, **{"class": "major"})


def corpus():
    clean = dict(verdict="NO_OBJECTIONS", issues=[])
    issue = dict(id="1", severity="MAJOR", owner="tester", location="./src/a.py:42:5", rule="r",
                 summary="Не учтён часовой пояс", fix="adjust", source="code")
    a = dict(verdict="OBJECTIONS", reviewer="code", issues=[issue], positive_notes=["ok", "ok"])
    other = dict(issue, source="deliver-correctness-reviewer", confidence="CONFIRMED",
                 severity="BLOCKER", location="/repo/src/a.py:45", fix="", summary=issue["summary"]+" клиента")
    b = dict(a, issues=[other], reviewer=other["source"], diff_base="main")
    yield "merge", [a, b], 0
    yield "reversed", [b, a], 0
    yield "one", [clean], 0
    yield "three", [clean, a, b], 0
    yield "clean", [clean, clean], 0
    yield "minor", [dict(clean, issues=[dict(other, severity="MINOR", confidence="PLAUSIBLE")]), clean], 0
    for field, value in (("summary", "Не записан результат"), ("location", "src/a.py:46"),
                         ("owner", "implementer"), ("sources", ["extra", "code"])):
        yield field, [a, dict(b, issues=[dict(other, **{field: value})])], 0
    yield "conflict", [clean, b, dict(a, diff_base="dev")], 1
    yield "verdict", [a, dict(b, verdict="NO_OBJECTIONS")], 1
    yield "invalid-first", [dict(clean, issues=None), None], 1
    yield "invalid-after-conflict", [b, dict(a, diff_base="dev"), "{}"], 1
    yield "confidence", [a, dict(b, issues=[dict(other, confidence="PLAUSIBLE")])], 1
    yield "missing", [a, None], 1
    yield "syntax", [a, '{"issues":'], 1
    yield "usage", [], 1


def write(names, docs):
    for name, doc in zip(names, docs):
        path = Path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        if doc is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(doc if isinstance(doc, str) else json.dumps(doc))


def normalized(path):
    report = json.loads(path.read_text())
    time.strptime(report.pop("created_at"), "%Y-%m-%dT%H:%M:%SZ")
    return report


def invoke(script, names, env=None):
    return subprocess.run(["bash", script, OUT, *names], env=env, capture_output=True, timeout=30)


def compare(scripts):
    cases = {}
    OUT.parent.mkdir()
    for title, docs, expected in corpus():
        names = [f"./input {i}.json" for i in range(len(docs))]
        write(names, docs)
        results = []
        for script in scripts.values():
            OUT.write_bytes(b"sentinel")
            proc = invoke(script, names)
            require(proc.returncode == expected, f"{title}: {proc.stderr!r}")
            if expected:
                require(OUT.read_bytes() == b"sentinel", "modified on error")
            results.append((proc.returncode, proc.stdout, proc.stderr, None if expected else normalized(OUT)))
        require(results[0] == results[1], f"{title}: {results!r}")
        cases[title] = results[0][-1]["verdict"] if not expected else "error"
    return cases


def count(script, names):
    # Trace external programs in a separate run. exec preserves the caller PID.
    with tempfile.TemporaryDirectory() as folder:
        log = Path(folder)/"programs"
        for name in ("bash", "dirname", "python3", "jq"):
            file = Path(folder)/name
            file.write_text(f"""#!/bin/bash
printf '%s %s\\n' "$$" {name} >> {shlex.quote(str(log))}
exec {shlex.quote(shutil.which(name))} "$@"
""")
            file.chmod(0o700)
        proc = invoke(script, names, dict(os.environ, PATH=folder+os.pathsep+os.environ["PATH"]))
        proc.check_returncode()
        records = [line.split() for line in log.read_text().splitlines()]
        return dict(pids=len({pid for pid, cmd in records}), programs=Counter(cmd for pid, cmd in records))


def series(base):
    scripts = {"base": base/COMMAND, "current": ROOT/COMMAND}
    cases = compare(scripts)
    names = list(checks.reports(STATE).values())
    docs = [dict(doc, **STATE, reviewer=role) for role, doc in zip(checks.reports(STATE), next(corpus())[1][::-1])]
    write(names, docs)
    counts = {name: count(script, names) for name, script in scripts.items()}
    reference = normalized(OUT)
    merged = workspace.DATA / "reports/merged-3.json"
    checks.review(STATE)  # import warmup for the resident engine
    runs = []
    for i in range(20):
        order = ["base", "current"] if i % 2 == 0 else ["current", "base"]
        for version in [*order, "control", "engine"]:
            start = time.perf_counter_ns()
            if version == "engine":
                checks.review(STATE)
            else:
                invoke(scripts.get(version, scripts["base"]), names).check_returncode()
            ms = (time.perf_counter_ns() - start) / 1e6
            require(normalized(merged if version == "engine" else OUT) == reference, "different output")
            runs.append(dict(operation=version, size=2, edit=False, ms=ms))
    return dict(system=platform.system(), python=platform.python_version(),
                jq=subprocess.check_output(["jq", "--version"], text=True).strip(),
                cases=cases, counts=counts, runs=runs, summary=summary(runs))


if __name__ == "__main__":
    baseline = Path(sys.argv[1]).resolve()
    original = Path.cwd()
    with tempfile.TemporaryDirectory() as tmp:
        try:
            os.chdir(tmp)
            print(json.dumps(series(baseline), indent=2))
        finally:
            os.chdir(original)
