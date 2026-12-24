"""Measure Linux guest storage separately from the uninstrumented CLI series."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time


def measure_sync(stats):
    import os
    import stat
    sync, replace = os.fsync, os.replace
    stats["io"] = []

    def timed(name, fn, *args):
        start = time.perf_counter_ns()
        result = fn(*args)
        stats["io"].append([name, (time.perf_counter_ns() - start) / 1e6])
        return result

    def fsync(fd):
        kind = "directory" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file"
        return timed(kind, sync, fd)

    def rename(src, dst):
        name = Path(dst).name
        return timed(name if name in ("state.json", "progress.json") else "metrics", replace, src, dst)

    os.fsync, os.replace = fsync, rename


def sample(folder):
    import bench
    from unittest.mock import patch
    probe = bench.probe
    rows = []
    order = ["file", "state.json", "directory", "file", "progress.json", "directory", "file", "metrics"]

    def capture(work, op, *args, **kwargs):
        bench.require(op == "cli" and Path(folder) in work.parents, "unexpected fixture")
        stats, result = probe(work, "storage", *args, **kwargs)
        bench.require([label for label, ms in stats["io"]] == order, "commit sequence changed")
        rows.extend(stats["io"])
        return stats, result

    tempfile.tempdir = folder
    with patch.object(bench, "probe", capture):
        totals = bench.flow()
    return dict(engine_ms=totals["engine_ms"], io=rows)


def series(roots, repeats):
    from paired86 import revision
    media = {p: subprocess.check_output(["stat", "-f", "-c", "%T", p], text=True).strip()
             for p in ("/tmp", "/dev/shm")}
    if media["/dev/shm"] != "tmpfs" or media["/tmp"] == "tmpfs":
        raise ValueError("need distinct Linux filesystems")
    versions = {r.name: revision(r) for r in roots}
    if list(versions) != ["base", "prior", "input"] or len(roots) != 3:
        raise ValueError("use base, prior, input directories in that order")
    runs = []
    for i in range(repeats):
        for j, path in enumerate(list(media)[::(-1 if i % 2 else 1)]):
            for root in roots[::(-1 if (i // 2 + j) % 2 else 1)]:
                raw = subprocess.check_output([sys.executable, "-B", root/"evals/performance/storage103.py",
                                               "--sample", path])
                runs.append(dict(pair=i, version=root.name, folder=path, **json.loads(raw)))
    if versions != {r.name: revision(r) for r in roots}:
        raise ValueError("engine changed")
    return dict(media=media, engines=versions, runs=runs)


if __name__ == "__main__":
    if sys.argv[1] == "--sample":
        print(json.dumps(sample(sys.argv[2])))
    else:
        print(json.dumps(series([Path(s).resolve() for s in sys.argv[1:]], 20)))
