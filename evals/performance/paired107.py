"""First #107 slice: new-process next on the #102 fixture, read-only implementations."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import statistics
import subprocess
import tempfile
import time

import bench

REF = "72239d5831256c8a9e9bacc83c49cdbfcff894c4"
ORDER = ("python", "portable", "rust", "control")
EVALS = bench.HERE.parent


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def measure(command, work):
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        env = dict(bench.ENV, HOME=str(work.parent))
        start = time.perf_counter_ns()
        with subprocess.Popen(command, cwd=work, stdout=out, stderr=err,
                              stdin=subprocess.DEVNULL, env=env) as proc:
            _, status, usage = os.wait4(proc.pid, 0)
            elapsed = time.perf_counter_ns() - start
            proc.returncode = os.waitstatus_to_exitcode(status)
        err.seek(0)
        error = err.read()
        bench.require(proc.returncode == 0 and not error, error[-500:])
        out.seek(0)
        reply = json.load(out)
    rss = usage.ru_maxrss / (1024 if platform.system() == "Linux" else 1024**2)
    return reply, dict(ms=elapsed / 1e6, rss_mib=round(rss, 4))


def normalize(reply, root):
    path = Path(reply["instructions"]["path"])
    bench.require(path.is_file() and reply["step"] == "implement", "unexpected instructions")
    reply["instructions"]["path"] = path.relative_to(root).as_posix()
    return bench.digest(reply)


def summarize(rows):
    bench.require(len(rows) >= 80 and len(rows) % 8 == 0, "need >=20 balanced blocks")
    for n in range(len(rows)//4):
        group = rows[n*4:n*4+4]
        bench.require(tuple(r["variant"] for r in group) == ORDER[::(-1)**n]
                      and all(r["pair"] == n for r in group), "bad block")
    bench.require(len({r["reply"] for r in rows}) == 1, "different answers")
    result = {}
    for variant in ORDER:
        item = result[variant] = {}
        for key in ("ms", "rss_mib"):
            values = sorted(r[key] for r in rows if r["variant"] == variant)
            bench.require(all(math.isfinite(x) and x > 0 for x in values), "invalid observation")
            item[key] = dict(median=round(statistics.median(values), 3),
                             p95=round(values[math.ceil(0.95 * len(values))-1], 3))
    return result


def prepare(tmp, reference=None):
    target = {("Darwin", "arm64"): ("macos-arm64", "aarch64-apple-darwin"),
              ("Linux", "aarch64"): ("linux-arm64", "aarch64-unknown-linux-gnu"),
              ("Linux", "x86_64"): ("linux-x86_64", "x86_64-unknown-linux-gnu")}
    name, triple = target[platform.system(), platform.machine()]
    archive = EVALS / "results/121" / f"deliver-{triple}.tar.gz"
    reader = EVALS / "results/106" / f"deliver-read-{name}"
    checks = dict(portable=sha(archive), rust=sha(reader))
    bench.require(checks["portable"] == json.loads((EVALS/"portability/results121.json").read_text())[triple]["sha256"]
                  and checks["rust"] == json.loads((EVALS/"rust/results106.json").read_text())["targets"][name]["sha256"],
                  "unverified candidate")
    baseline = tmp / "baseline"
    baseline.mkdir()
    src = reference.read_bytes() if reference else subprocess.check_output(["git", "archive", REF, "bin", "lib", "skills", "agents", "schemas",
                                   "hooks", "docs", ".claude-plugin"], cwd=bench.ROOT)
    subprocess.run(["tar", "-xf", "-", "-C", baseline], input=src, check=True)
    subprocess.run(["tar", "-xf", archive, "-C", tmp], check=True)
    portable = tmp / "deliver"
    python = baseline / "bin/deliver-engine"
    commands = dict(python=[python, "next"], control=[python, "next"],
                    portable=[portable/"bin/deliver-engine", "next"],
                    rust=[reader, "next", "--plugin-root", baseline])
    return name, checks, baseline, portable, commands


def sample(tmp, repeats):
    name, checks, baseline, portable, commands = prepare(tmp)
    python = commands["python"][0]
    rows = []
    with bench.fixture(12) as work:
        bench.call(work, python, *bench.init_args("code-first"))
        state = work / bench.STATE
        before = sha(state)
        expected = normalize(json.loads(bench.call(work, python, "next")), baseline)
        for n in range(repeats):
            for variant in ORDER[::(-1)**n]:
                reply, metrics = measure(commands[variant], work)
                actual = normalize(reply, portable if variant == "portable" else baseline)
                bench.require(actual == expected and sha(state) == before, "answer or state changed")
                rows.append(dict(pair=n, variant=variant, reply=actual, **metrics))
    return dict(reference=REF, target=name, os=platform.release(), hashes=checks,
                python=bench.call(tmp, "python3", "--version").strip(),
                portable=bench.call(tmp, portable/"runtime/bin/python3.13", "--version").strip(),
                operation="cold_next", size=12, state=before, rows=rows, summary=summarize(rows))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=20)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        print(json.dumps(sample(Path(directory).resolve(), args.repeats), indent=2))
