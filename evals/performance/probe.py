"""One fresh Python process per sample. Only run inside bench.py's fixture."""
import contextlib
import io
import json
from pathlib import Path
import resource
import subprocess
import sys
import time


def elapsed(start):
    return (time.perf_counter_ns() - start) / 1e6


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
    start = time.perf_counter_ns()
    from deliver_engine import cli, store, workspace
    stats = dict(import_ms=elapsed(start), git_calls=0, git_ms=0., test_calls=0, test_ms=0.,
                 other_calls=0, other_ms=0., read_bytes=0)
    run = subprocess.run
    fingerprint = workspace.fingerprint

    def timed(argv, *args, **kwargs):
        kind = "git" if argv[0] == "git" else "test" if argv[-1] == "test.py" else "other"
        start = time.perf_counter_ns()
        result = run(argv, *args, **kwargs)
        stats[kind + "_calls"] += 1
        stats[kind + "_ms"] += elapsed(start)
        return result

    def counted(path):
        value = fingerprint(path)
        if value is not None:
            # Every tracked fixture file has 64 bytes. No extra stat on the hot path.
            stats["read_bytes"] += path.stat().st_size if path.name in ("plan.md", "test.py") else 64
        return value

    op = sys.argv[1]
    if op == "storage":
        from storage103 import measure_sync
        measure_sync(stats)
        op = "cli"
    if op in ("inspect", "publication", "persist"):
        state = store.load(store.STATE)
    if op == "publication":
        expected = json.loads(sys.argv[2])
    if op == "cli":
        loads = json.loads
        stats["state_parses"] = 0

        def counted_loads(*args, **kwargs):
            result = loads(*args, **kwargs)
            if isinstance(result, dict) and "journal" in result and "version" in result:
                stats["state_parses"] += 1
            return result

        json.loads = counted_loads
    subprocess.run = timed
    workspace.fingerprint = counted
    start = time.perf_counter_ns()
    if op == "cli":
        sys.argv = ["deliver-engine", *sys.argv[2:]]
        with contextlib.redirect_stdout(io.StringIO()) as output:
            if cli.main():
                raise RuntimeError("CLI failed")
        result = loads(output.getvalue())
        stats["review_schema_loaded"] = int("deliver_engine.review_schema" in sys.modules)
    elif op == "checkout":
        result = workspace.checkout(".")
    elif op == "inspect":
        result = workspace.inspect(state)
    elif op == "publication":
        # Read-only snapshot comparison from actions._publish, without forge access.
        result = workspace.evidence(state, workspace.inspect(dict(state, step="publish"))["files"])
        if result != expected:
            raise ValueError("changed_during_publication")
    elif op == "load":
        result = store.load(store.STATE)
    elif op == "persist":
        store.persist(state)
        result = state
    else:
        raise ValueError(op)
    stats["ms"] = elapsed(start)
    if sys.platform == "linux":
        # ru_maxrss can retain the parent's pre-exec high water mark.
        lines = Path("/proc/self/status").read_text().splitlines()
        high, = [line for line in lines if line.startswith("VmHWM:")]
        stats["rss_bytes"] = int(high.split()[1]) * 1024
    else:
        stats["rss_bytes"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if op in ("checkout", "inspect"):
        result = dict(snapshot=workspace.digest(result["files"]), count=len(result["files"]))
    if op in ("load", "persist"):
        result = dict(revision=result["revision"])
    print(json.dumps([stats, result]))


if __name__ == "__main__":
    main()
