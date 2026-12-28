"""Release #123 vs 2.8 on the #107 fixtures. No host configuration or network."""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import sys

import bench
from bench import require
from operations107 import timed
from paired107 import REF, normalize, sha
from report107 import STEPS, stats

ORDER = ("python", "rust", "control")
READ = {"state": ["validate-state"], "checkout": ["snapshot"], "inspect": ["snapshot", "--inspect"]}


def noisy(rows, part=None):
    def times(v):
        return stats([r["parts"][part] if part else r for r in rows if r["variant"] == v], "ms")
    return any(abs(c / b - 1) >= .05 for c, b in zip(times("control"), times("python")))


def series(meta, operation, size, edit, sample, pilot):
    for trial in (1, 2):
        rows = []
        for n in range(2 if pilot else 20):
            block = sample(n, ORDER[::(-1)**n])
            require(len({r["reply"] for r in block}) == 1, "different outcomes")
            rows.extend(dict(pair=n, **r) for r in block)
            if n in (0, 9, 19):
                print(operation, size, edit, trial, n+1, file=sys.stderr, flush=True)
        print(json.dumps(dict(**meta, operation=operation, size=size, edit=edit,
                              trial=trial, rows=rows)), flush=True)
        if pilot or not (noisy(rows) or operation == "gate_b" and any(noisy(rows, s) for s in STEPS)):
            break


def route(cli, extra=None):
    parts = {}
    decisions = []
    def runner(work, *args):
        step = "init" if args[0] == "init" else args[-1]
        if step == "init":
            cfg = work / bench.DATA / "config.json"
            doc = json.loads(cfg.read_bytes())
            doc.update(test=[sys.executable, "-IB", str(bench.ROOT / "engine-rs/junit_script.py"), "test.py"],
                       regression=dict(format="junit", path="test.py", id="test.py"))
            cfg.write_text(json.dumps(doc))
        reply, parts[step] = timed([cli, *args], work)
        require(reply["revision"] == len(parts)-1, "revision mismatch")
        decisions.append([reply[k] for k in ("step", "revision", "expected", "gates")])
        if step == "red" and extra:
            extra(work, reply)
        return reply
    end = bench.flow(runner=runner)
    require(tuple(parts) == STEPS and end["revision"] == 4, "incomplete route")
    return dict(parts=parts, reply=bench.digest(decisions), outcome="gate_b/waiting/4",
                ms=sum(v["ms"] for v in parts.values()), rss_mib=max(v["rss_mib"] for v in parts.values()))


def run(root, sizes, pilot):
    base, rust = root / "baseline", root / "package/plugin"
    roots = dict(python=base, control=base, rust=rust)
    cli = {k: v / "bin/deliver-engine" for k, v in roots.items()}
    meta = dict(target=platform.system()+"-"+platform.machine(), reference=REF, os=platform.release(),
                python=bench.call(root, "python3", "--version").strip(),
                git=bench.call(root, "git", "--version").strip(),
                hashes=dict(python=sha(cli["python"]), rust=sha(cli["rust"]),
                            project=sha(bench.ROOT/"engine-rs/junit_script.py")))
    require(json.loads(bench.call(root, cli["rust"], "doctor"))["runtime"] == "rust", "wrong build")

    def resume(n, order):
        block = []
        def extra(work, view):
            state = work/bench.STATE
            original = sha(state)
            for label in order:
                answer, cost = timed([cli[label], "next"], work)
                require(answer["flow_id"] == view["flow_id"] and answer["revision"] == 1
                        and sha(state) == original, "bad post-RED read")
                block.append(dict(variant=label, reply=normalize(answer, roots[label]), **cost))
        route(cli["rust"], extra)
        return block

    def read(n, order):
        block = []
        for label in order:
            if op == "next":
                command = [cli[label], "next"]
            elif label == "rust":
                command = [cli[label], *READ[op]]
            else:
                command = ["python3", "-B", bench.HERE/"read107.py", base/"lib", op]
            answer, cost = timed(command, work)
            digest = normalize(answer, roots[label]) if op == "next" else bench.digest(answer)
            require(digest == expected, f"mismatch {label} {op} {str(answer)[:240]}")
            require(sha(state) == original and sha(cache) == cache_hash, "state/cache changed")
            block.append(dict(variant=label, reply=digest, **cost))
        return block

    for size in sizes:
        if size == 12:
            series(meta, "gate_b", size, True, lambda n, order: [
                dict(variant=v, **route(cli[v])) for v in order], pilot)
            series(meta, "resume", size, False, resume, pilot)
        for checkout in ([False] if size == 12 else [False, True]):
            with bench.fixture(size) as work:
                bench.call(work, cli["python"], *bench.init_args("code-first"))
                state = work/bench.STATE
                original = sha(state)
                s = json.loads(state.read_bytes())
                cache = work/bench.DATA/"fingerprints.bin"
                cache_hash = s["fingerprint_cache"]
                require(sha(cache) == cache_hash and cache.stat().st_size == 64*size, "bad cache")
                config = dict(meta, cache_bytes=cache.stat().st_size, state_bytes=state.stat().st_size,
                              state=original, cache=cache_hash)
                if size == 12:
                    op = "next"
                    expected = normalize(json.loads(bench.call(work, cli["python"], op)), base)
                    series(config, op, size, False, read, pilot)
                if not checkout and size in (12, 100000):
                    op = "state"
                    expected = bench.digest({k: s[k] for k in ("version", "mode", "flow_id", "revision", "step")})
                    series(config, op, size, False, read, pilot)
                if size != 12:
                    op = "checkout" if checkout else "inspect"
                    files = s["before"]["files"]
                    for edit in (False, True):
                        if edit:
                            bench.edit_one(work)
                            mode = files[bench.PRODUCT].split(":")[0]
                            files[bench.PRODUCT] = mode + ":" + hashlib.sha256(b"x"*64).hexdigest()
                        expected = bench.digest(dict(snapshot=bench.digest(files), count=size))
                        series(config, op, size, edit, read, pilot)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--pilot", action="store_true")
    parser.add_argument("sizes", nargs="+", type=int, choices=[12, 1000, 10000, 100000])
    opts = parser.parse_args()
    run(opts.root.resolve(), opts.sizes, opts.pilot)
