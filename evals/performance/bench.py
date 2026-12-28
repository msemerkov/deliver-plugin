"""Offline shared benchmark for #85 and #102. Standard library and Git only."""
import argparse
from collections import Counter
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CLI = ROOT / "bin/deliver-engine"
DATA = Path(".agents/deliver")
STATE = DATA / "state.json"
PLAN = "product must contain fixed"
PRODUCT = "src/0000/000"
ENV = dict(PATH=os.environ["PATH"], GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
           GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0", GIT_AUTHOR_NAME="Fixture",
           GIT_AUTHOR_EMAIL="test@example.invalid", GIT_COMMITTER_NAME="Fixture",
           GIT_COMMITTER_EMAIL="test@example.invalid", PYTHONDONTWRITEBYTECODE="1", PYTHONHASHSEED="0")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def call(work, *argv, trace=None):
    env = dict(ENV, HOME=str(work.parent))
    if trace is not None:
        env["GIT_TRACE2_EVENT"] = str(trace)
    p = subprocess.run(argv, cwd=work, env=env, capture_output=True,
                       stdin=subprocess.DEVNULL, text=True, timeout=900)
    if p.returncode:
        raise RuntimeError(f"{argv[0]} failed: {p.stderr[-1500:]}")
    return p.stdout


@contextmanager
def fixture(size):
    require(size >= 2, "at least two files required")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        main, work = root/"main", root/"work"
        main.mkdir()
        call(main, "git", "init", "-q", "-b", "main")
        (main/".gitignore").write_bytes(b".agents/\n#".ljust(64, b"x"))
        for i in range(size - 1):
            folder = main/"src"/f"{i // 1000:04}"
            if i % 1000 == 0:
                folder.mkdir(parents=True)
            (folder/f"{i % 1000:03}").write_bytes(hashlib.sha256(str(i).encode()).hexdigest().encode())
        call(main, "git", "add", ".")
        call(main, "git", "commit", "-qm", "seed")
        call(main, "git", "worktree", "add", "-qb", "feature/bench", work)
        data = work/DATA
        data.mkdir(parents=True)
        (data/"plan.md").write_text(PLAN)
        (data/"config.json").write_text(json.dumps(dict(product=["src"], tests=["test.py"],
            expected_failure="broken", test=[sys.executable, "-B", "test.py"])))
        yield work


def init_args(order):
    return ["init", "--host", "test", "--data-class", "fixture", "--config", str(DATA/"config.json"),
            "--base", "main", "--route", "light", "--order", order]


def initialize(work):
    call(work, CLI, *init_args("code-first"))
    return json.loads((work/STATE).read_text())


def edit_one(work):
    (work/PRODUCT).write_bytes(b"x" * 64)


def probe(work, op, *args, trace=None):
    start = time.perf_counter_ns()
    raw = call(work, sys.executable, "-B", HERE/"probe.py", op, *args, trace=trace)
    wall = (time.perf_counter_ns() - start) / 1e6
    stats, result = json.loads(raw)
    stats["process_ms"] = wall
    return stats, result


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def snapshots(work, state, edit):
    files = state["before"]["files"].copy()
    if edit:
        files[PRODUCT] = files[PRODUCT].split(":")[0] + ":" + hashlib.sha256(b"x" * 64).hexdigest()
    hashes = dict(snapshot=digest(files), spec_hash=state["spec_hash"],
                  contract_hash=state["contract_hash"], base=state["diff_base"])
    rows = []
    for op in ("checkout", "inspect", "run", "publication"):
        if op == "run":
            stats, result = probe(work, "cli", "run", "--flow", state["flow_id"], "--rev", "0", "--id", "inspect")
            require(result["operation"] == "inspect" and result["git"]["main_unchanged"]
                    and result["git"]["changed_since_event"] == ([PRODUCT] if edit else []), op)
        elif op == "publication":
            stats, result = probe(work, op, json.dumps(hashes))
        else:
            stats, result = probe(work, op)
            require(result == dict(snapshot=hashes["snapshot"], count=len(files)), op)
        rows.append(dict(stats, operation=op, size=len(files), edit=edit, state_bytes=(work/STATE).stat().st_size))
    return rows


def summary(rows):
    groups = {}
    for row in rows:
        key = row["operation"], row["size"], row["edit"]
        groups.setdefault(key, []).append(row)
    result = []
    for (op, size, edit), group in sorted(groups.items()):
        item = dict(operation=op, size=size, edit=edit, n=len(group))
        for field in group[0].keys() - item.keys():
            values = sorted(row[field] for row in group)
            item[field] = dict(median=round(statistics.median(values), 3),
                               p95=round(values[math.ceil(.95*len(values))-1], 3))
        result.append(item)
    return result


def measure(size, repeats):
    with fixture(size) as work:
        state = initialize(work)
        require(len(state["before"]["files"]) == size, "wrong size")
        for op in ("load", "persist"):
            for _ in range(repeats):
                stats, result = probe(work, op)
                require(result == {"revision": 0}, op)
                yield dict(stats, operation=op, size=size, edit=False, state_bytes=(work/STATE).stat().st_size)
        require(json.loads((work/STATE).read_text()) == state, "state drift")
        original = (work/PRODUCT).read_bytes()
        for i in range(repeats):
            for edit in (False, True) if i % 2 == 0 else (True, False):
                if edit:
                    edit_one(work)
                else:
                    (work/PRODUCT).write_bytes(original)
                yield from snapshots(work, state, edit)
            print(f"{size}: {i+1}/{repeats}", file=sys.stderr, flush=True)
        require(json.loads((work/STATE).read_text()) == state, "run modified state")


def flow(trace=None, *, runner=None):
    """Five CLI processes to Gate B, without model calls or operator decisions."""
    with fixture(12) as work:
        samples = []

        def command(*args):
            if runner is not None:
                return runner(work, *args)
            stats, result = probe(work, "cli", *args, trace=trace)
            samples.append(stats)
            return result

        state = command(*init_args("tests-first"))
        for step in ("red", "implement", "green", "review"):
            require(state["step"] == step, step)
            if step == "red":
                (work/"test.py").write_text(
                    f'from pathlib import Path\nassert Path("{PRODUCT}").read_text()=="fixed", "broken"')
            elif step == "implement":
                (work/PRODUCT).write_text("fixed")
            elif step == "review":
                for role, path in state["reports"].items():
                    report = dict(state["report_fields"], reviewer=role, verdict="NO_OBJECTIONS", issues=[])
                    (work/path).write_text(json.dumps(report))
            action = ["run"] if step in ("red", "green") else ["event", step]
            state = command(*action, "--flow", state["flow_id"], "--rev", str(state["revision"]), "--id", step)
        require(state["step"] == "gate_b" and state["gates"]["gate_b"] == "waiting", "Gate B")
        if runner is not None:
            return state
        totals = {key: sum(s[key] for s in samples) for key in
                  ("git_calls", "test_calls", "other_calls", "git_ms", "test_ms", "other_ms", "import_ms")}
        require(totals["test_calls"] == 2, "invalid test attribution")
        totals["review_schema_loaded"] = samples[-1]["review_schema_loaded"]
        require(totals["other_calls"] + totals["review_schema_loaded"] == 1, "review validator missing")
        wall = sum(s["process_ms"] for s in samples)
        return dict(totals, operation="gate_b", size=12, edit=True, ms=wall, cli_calls=len(samples),
                    engine_ms=wall - totals["test_ms"], rss_bytes=max(s["rss_bytes"] for s in samples),
                    state_bytes=(work/STATE).stat().st_size)


def git_counts():
    """Collect only Git subcommand names, outside the timed series."""
    with tempfile.TemporaryDirectory() as tmp:
        trace = Path(tmp).resolve()/"events"
        sample = flow(trace)
        counts = Counter()
        for line in trace.read_text().splitlines():
            event = json.loads(line)
            if event["event"] == "start" and "/" not in event["sid"]:
                args = event["argv"][1:]
                counts[args[1] if args[0] == "--no-optional-locks" else args[0]] += 1
        require(sum(counts.values()) == sample["git_calls"], "Git trace differs from process count")
        return counts


def contract():
    """Replay #101 with the native binary. Time invocations outside inventory scans."""
    import unittest
    sys.path.insert(0, str(ROOT/"tests/engine"))
    import test_cli_contract as cases
    require(cases.CLI == CLI, "unset DELIVER_TEST_CLI for the pinned baseline")
    rows = []

    class Timed(cases.CliContract):
        def invoke(self, *args, reason=None):
            start = time.perf_counter_ns()
            value = super().invoke(*args, reason=reason)
            ms = (time.perf_counter_ns() - start) / 1e6
            label = args[1] if args[0] == "--compact" else args[0]
            outcome = reason or ("duplicate" if value.get("duplicate") else "ok")
            rows.append(dict(operation=f"{self._testMethodName}/{label}/{outcome}", size=2,
                             edit=False, ms=ms))
            return value

    suite = unittest.defaultTestLoader.loadTestsFromTestCase(Timed)
    result = unittest.TextTestRunner().run(suite)
    require(result.wasSuccessful() and not result.skipped and result.testsRun >= 6, "contract failed")
    return rows


def scenarios(repeats):
    for _ in range(repeats):
        yield from contract()
        yield flow()
    with fixture(12) as work:
        initialize(work)
        for _ in range(repeats):
            start = time.perf_counter_ns()
            raw = call(work, CLI, "next")
            wall = (time.perf_counter_ns() - start) / 1e6
            require(json.loads(raw)["step"] == "implement", "unexpected next")
            yield dict(operation="cold_next", size=12, edit=False, ms=wall)
            stats, result = probe(work, "cli", "next")
            require(result["step"] == "implement", "unexpected next")
            yield dict(stats, operation="profile_next", size=12, edit=False)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sizes", nargs="+", type=int, default=[1000, 10000, 100000])
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--revision", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--scenarios", action="store_true")
    mode.add_argument("--git-counts", action="store_true")
    args = parser.parse_args()
    require(args.repeats > 0 and len(set(args.sizes)) == len(args.sizes), "invalid sample plan")
    if args.git_counts:
        print(json.dumps(dict(revision=args.revision, git=git_counts()), sort_keys=True))
        return
    rows = (list(scenarios(args.repeats)) if args.scenarios else
            [row for size in args.sizes for row in measure(size, args.repeats)])
    print(json.dumps(dict(revision=args.revision, system=platform.system(), kernel=platform.release(),
                          arch=platform.machine(), python=platform.python_version(),
                          git=subprocess.check_output(["git", "--version"], text=True).strip(),
                          summary=summary(rows), samples=rows), sort_keys=True))


if __name__ == "__main__":
    main()
