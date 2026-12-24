"""Offline comparison of archived test artifacts against identical product code."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from time import perf_counter

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent/"experiment93"))
from fixtures import REF, ROOT, product, regress, run_tests

MODES = ("base", "plain", "light", "full")
MUTATIONS = {
    "14": [
        ("raw_duration", "zip(events, events[1:])", 'zip(state["journal"], state["journal"][1:])'),
        ("last_intervention", "interventions = sum(1 for event in events",
         'interventions = sum(1 for event in {e["event_id"]: e for e in state["journal"]}.values()'),
    ],
    "13": [
        ("ignore_sha", 'evidence.get("sha") == state.get("pushed_sha")', "True"),
        ("ignore_interval", "published <= finished <= cutoff", "True"),
        ("ignore_status", 'evidence.get("status") == "success"', "True"),
    ],
    "17": [
        ("events_threshold", "if n >= 2", "if totals[cause] >= 2"),
        ("exclude_two", "if n >= 2", "if n > 2"),
        ("exclude_three", "if n >= 2", "if n == 2"),
        ("lost_repeats", "events=totals[cause]", "events=n"),
        ("lost_singletons", "failure_counts=dict(totals)",
         "failure_counts={k:v for k,v in totals.items() if affected[k]>=2}"),
    ],
}


def work(base, name):
    path = base/"runs"/name
    if name.endswith("-plain"):
        return path
    folder, = (path/".agents/worktrees").glob("*")
    return folder


def variants(case, reference, fixed):
    yield "control", fixed
    yield "release", reference
    yield "original_bug", regress(case, reference)
    for name, old, new in MUTATIONS[case]:
        if fixed.count(old) != 1:
            raise ValueError("unexpected source: " + name)
        yield name, fixed.replace(old, new)


def detected(result):
    if result.returncode == 0 and "\nOK" in result.stderr and "Ran 0 tests" not in result.stderr:
        return False
    if (result.returncode == 1 and "FAIL: " in result.stderr and "ERROR:" not in result.stderr
            and "FAILED (failures=" in result.stderr):
        return True
    raise ValueError("unexpected test outcome")


def replay(base, timings=None):
    data = {}
    for case in MUTATIONS:
        target = product(case)
        reference = subprocess.check_output(["git", "show", REF+":"+target], cwd=ROOT, text=True)
        source = base/case/"input"
        if (source/target).read_text() != regress(case, reference):
            raise ValueError("changed fixture")
        fixed = reference
        if case == "13":
            fixed = reference.replace(
                '    if (state["step"] == "done" and events[-1].get("type") in ("ci", "sync_ci")',
                '    event_type = events[-1].get("type")\n'
                '    if (state["step"] == "done" and event_type in ("ci", "sync_ci")\n'
                '            and (event_type == "ci" or state.get("pushed_sha"))')
        if fixed != (work(base, case+"-full")/target).read_text():
            raise ValueError("unexpected control")
        for mode in MODES:
            candidate = source if mode == "base" else work(base, case+"-"+mode)
            tests = candidate/"tests/engine"
            if any(path.is_symlink() for path in tests.rglob("*")):
                raise ValueError("unexpected test link")
            findings = []
            targeted = []
            test_id = None
            if mode in ("light", "full"):
                flow = json.loads((candidate/".agents/deliver/state.json").read_text())
                test_id, = [e["evidence"]["checks"]["test"]["test_id"]
                            for e in flow["journal"] if e["step"] == "red"]
            for name, code in variants(case, reference, fixed):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)/"copy"
                    shutil.copytree(source, root)
                    shutil.copytree(tests, root/"tests/engine", dirs_exist_ok=True)
                    (root/target).write_text(code)
                    runs = [("discover", findings)]
                    if test_id:
                        runs.append((test_id, targeted))
                    for scope, hits in runs:
                        start = perf_counter()
                        result = run_tests(root, scope)
                        if timings is not None:
                            timings.append(dict(case=case, mode=mode, variant=name,
                                                scope="all" if scope == "discover" else "target",
                                                ms=round((perf_counter()-start)*1000)))
                        if detected(result):
                            hits.append(name)
            if "control" in findings or "control" in targeted:
                raise ValueError("test failed on reference")
            data[case+"-"+mode] = findings
            if test_id:
                data[case+"-"+mode+"-target"] = targeted
    return data


if __name__ == "__main__":
    times = []
    print(json.dumps(replay(Path(sys.argv[1]).resolve(), times), indent=2))
    if "--timing" in sys.argv:
        print(json.dumps(times), file=sys.stderr)
