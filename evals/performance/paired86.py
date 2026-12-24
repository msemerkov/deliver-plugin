"""Paired #85 inspect probes on a single fixture, without writes between versions."""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import sys

from bench import (DATA, HERE, PRODUCT, ROOT, STATE, call, digest, edit_one,
                   fixture, initialize, require, summary)


def revision(root):
    h = hashlib.sha256()
    for path in sorted((root / "lib/deliver_engine").glob("*.py")):
        h.update(path.name.encode() + b"\0" + path.read_bytes())
    return h.hexdigest()


def pairs(base, size, repeats):
    before = revision(base)
    candidate = revision(ROOT)
    require(before != candidate, "expected two different engines")
    rows = []
    with fixture(size) as work:
        state = initialize(work)
        cache = work / DATA / "fingerprints.bin"
        require(hashlib.sha256(cache.read_bytes()).hexdigest() == state["fingerprint_cache"], "missing cache")
        original = (work / PRODUCT).read_bytes()
        files = state["before"]["files"].copy()
        expected = {False: state["snapshot"]}
        files[PRODUCT] = files[PRODUCT].split(":")[0] + ":" + hashlib.sha256(b"x" * 64).hexdigest()
        expected[True] = digest(files)
        for i in range(repeats):
            for edit in (False, True) if i % 2 == 0 else (True, False):
                if edit:
                    edit_one(work)
                else:
                    (work / PRODUCT).write_bytes(original)
                order = ["baseline", "candidate"] if i % 2 == 0 else ["candidate", "baseline"]
                for label in [*order, "control"]:
                    probe = (HERE if label == "candidate" else base / "evals/performance") / "probe.py"
                    stats, result = json.loads(call(work, sys.executable, "-B", probe, "inspect"))
                    require(result == dict(snapshot=expected[edit], count=size), "snapshot mismatch")
                    rows.append(dict(operation=label, size=size, edit=edit, ms=stats["ms"],
                                     read_bytes=stats["read_bytes"], rss_bytes=stats["rss_bytes"]))
                print(i+1, edit, [round(r["ms"]) for r in rows[-3:]], file=sys.stderr, flush=True)
        require(json.loads((work / STATE).read_text()) == state, "state drift")
        require(revision(ROOT) == candidate and revision(base) == before, "engine changed")
        return dict(system=platform.system(), kernel=platform.release(), arch=platform.machine(),
                    python=platform.python_version(), git=call(work, "git", "--version").strip(),
                    baseline=before, candidate=candidate, cache_bytes=cache.stat().st_size,
                    samples=rows, summary=summary(rows))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("baseline", type=Path)
    parser.add_argument("--size", type=int, default=100000)
    parser.add_argument("--repeats", type=int, default=20)
    args = parser.parse_args()
    print(json.dumps(pairs(args.baseline.resolve(), args.size, args.repeats), indent=2))
