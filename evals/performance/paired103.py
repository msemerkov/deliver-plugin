"""Alternate #102 CLI processes from isolated engine trees, with a second 2.7 control."""
import argparse
import json
from pathlib import Path
import platform
import subprocess
import sys
import time

from bench import CLI, ROOT, call, contract, fixture, flow, initialize, probe, require
from paired86 import revision


def sample(full):
    rows = contract() if full else []
    rows.append(flow())
    with fixture(12) as work:
        initialize(work)
        start = time.perf_counter_ns()
        raw = call(work, CLI, "next")
        elapsed = (time.perf_counter_ns() - start) / 1e6
        require(json.loads(raw)["step"] == "implement", "unexpected next")
        rows.append(dict(operation="cold_next", size=12, edit=False, ms=elapsed))
        for command in ("next", "mode"):
            stats, result = probe(work, "cli", command)
            require(result.get("step") == "implement" if command == "next" else result["mode"] == "enforce",
                    "unexpected state")
            rows.append(dict(stats, operation=command, size=12, edit=False))
    return rows


def series(base, variants, repeats):
    roots = dict(base=base, current=ROOT, control=base)
    extra = {path.name: path for path in variants}
    require(len(extra) == len(variants) and not extra.keys() & roots.keys(), "duplicate engine")
    roots.update(extra)
    versions = {k: revision(v) for k, v in roots.items()}
    require(versions["base"] != versions["current"], "identical engines")
    rows = []
    for i in range(repeats):
        order = ["base", "current"] if i % 2 == 0 else ["current", "base"]
        for label in [*order, "control", *(list(extra) if i % 2 == 0 else reversed(extra))]:
            runner = roots[label] / "evals/performance/paired103.py"
            raw = subprocess.check_output([sys.executable, "-B", runner,
                                           "--sample", "short" if label in extra else "full"])
            rows.append(dict(pair=i, version=label, samples=json.loads(raw)))
        print(i + 1, [(r["version"], round(next(v["engine_ms"] for v in r["samples"]
                                              if v["operation"] == "gate_b"))) for r in rows[-len(roots):]],
              file=sys.stderr, flush=True)
    require(versions == {k: revision(v) for k, v in roots.items()}, "engine changed")
    return dict(system=platform.system(), kernel=platform.release(), arch=platform.machine(),
                python=platform.python_version(), git=subprocess.check_output(["git", "--version"], text=True).strip(),
                engines=versions, runs=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sample", choices=("short", "full"))
    parser.add_argument("--repeats", type=int, default=20)
    parser.add_argument("baseline", nargs="?", type=Path)
    parser.add_argument("variants", nargs="*", type=Path)
    args = parser.parse_args()
    if args.sample:
        print(json.dumps(sample(args.sample == "full")))
    else:
        print(json.dumps(series(args.baseline.resolve(), [p.resolve() for p in args.variants], args.repeats)))
