"""Offline cross-runtime #107 series. One complete JSON record per balanced trial."""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import statistics
import sys
import tempfile

import bench
from paired107 import ORDER, REF, measure, normalize, prepare, sha


def timed(command, work):
    if sys.platform != "linux":
        return measure(command, work)
    # A small exec'd GNU time parent avoids attributing the fixture driver's RSS to the child.
    with tempfile.NamedTemporaryFile() as peak:
        reply, stats = measure(["/usr/bin/time", "-f", "%M", "-o", peak.name, *command], work)
        stats["rss_mib"] = int(peak.read()) / 1024
        return reply, stats


def series(meta, operation, size, edit, sample):
    order = tuple(v for v in ORDER if operation != "gate_b" or v != "rust")
    for trial in (1, 2):
        rows = []
        for n in range(20):
            for variant in order[::(-1)**n]:
                stats = sample(variant)
                rows.append(dict(pair=n, variant=variant, **stats))
            if n in (0, 9, 19):
                print(operation, size, edit, trial, n+1, file=sys.stderr, flush=True)
        print(json.dumps(dict(**meta, operation=operation, size=size, edit=edit,
                              trial=trial, rows=rows)), flush=True)
        def times(label):
            values = sorted(r["ms"] for r in rows if r["variant"] == label)
            return statistics.median(values), values[18]
        if all(abs(a/b-1) < .05 for a, b in zip(times("control"), times("python"))):
            break


def route(cli):
    parts = {}
    def runner(work, *args):
        reply, stats = timed([cli, *args], work)
        parts[args[-1] if args[0] != "init" else "init"] = stats
        return reply
    result = bench.flow(runner=runner)
    bench.require(list(parts) == ["init", "red", "implement", "green", "review"]
                  and result["revision"] == 4, "route mismatch")
    return dict(parts=parts, ms=sum(v["ms"] for v in parts.values()),
                rss_mib=max(v["rss_mib"] for v in parts.values()), reply="gate_b/waiting/4")


def run(tmp, sizes, reference, checkout):
    name, hashes, base, portable, commands = prepare(tmp, reference)
    meta = dict(target=name, reference=REF, hashes=hashes, os=platform.release(),
                python=bench.call(tmp, "python3", "--version").strip(),
                portable=bench.call(tmp, portable/"runtime/bin/python3.13", "--version").strip(),
                git=bench.call(tmp, "git", "--version").strip())
    def read(label):
        root = portable if label == "portable" else base
        command = commands[label]
        if op != "next":
            if label == "rust":
                args = {"state": ["validate-state"], "checkout": ["snapshot"], "inspect": ["snapshot", "--inspect"]}
                command = [command[0], *args[op]]
            else:
                interpreter = [portable/"runtime/bin/python3.13", "-IBS"] if label == "portable" else ["python3", "-B"]
                command = [*interpreter, bench.HERE/"read107.py", root/"lib", op]
        answer, stats = timed(command, work)
        digest = normalize(answer, root) if op == "next" else bench.digest(answer)
        bench.require(digest == expected, f"mismatch {label} {op} {answer!s:.300}")
        bench.require(sha(state) == original, "state changed")
        if cache_hash:
            bench.require(sha(cache) == cache_hash, "cache changed")
        return dict(reply=digest, **stats)

    for size in sizes:
        if size == 12:
            series(meta, "gate_b", size, True, lambda label: route(commands[label][0]))
        with bench.fixture(size) as work:
            bench.call(work, commands["python"][0], *bench.init_args("code-first"))
            state = work/bench.STATE
            original = sha(state)
            s = json.loads(state.read_bytes())
            cache = work/bench.DATA/"fingerprints.bin"
            cache_hash = s.get("fingerprint_cache")
            bench.require(size < 100000 or (cache_hash and sha(cache) == cache_hash), "missing cache")
            config = dict(meta, cache_bytes=cache.stat().st_size if cache_hash else 0,
                          state_bytes=state.stat().st_size, state=original)
            if size == 12:
                op = "next"
                expected = normalize(json.loads(bench.call(work, commands["python"][0], op)), base)
                series(config, op, size, False, read)
            if not checkout and size in (12, 100000):
                op = "state"
                expected = bench.digest({k: s[k] for k in ("version", "mode", "flow_id", "revision", "step")})
                series(config, op, size, False, read)
            if size != 12:
                op = "checkout" if checkout else "inspect"
                files = s["before"]["files"]
                for edit in (False, True):
                    if edit:
                        bench.edit_one(work)
                        mode = files[bench.PRODUCT].split(":")[0]
                        files[bench.PRODUCT] = mode + ":" + hashlib.sha256(b"x"*64).hexdigest()
                    expected = bench.digest(dict(snapshot=bench.digest(files), count=size))
                    series(config, op, size, edit, read)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("sizes", nargs="+", type=int, choices=[12, 1000, 10000, 100000])
    cli.add_argument("--reference", type=Path)
    cli.add_argument("--checkout", action="store_true", help="measure uncached worktree snapshots separately")
    opts = cli.parse_args()
    if opts.checkout and 12 in opts.sizes:
        cli.error("--checkout requires repository sizes")
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp).resolve(), opts.sizes, opts.reference, opts.checkout)
