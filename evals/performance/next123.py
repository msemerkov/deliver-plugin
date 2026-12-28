"""Release #123 vs 2.8 on the same v2 fixture. Output only timings and checksums."""

import json
import math
import platform
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bench
from paired107 import measure, sha, REF


def sample(binary):
    rows = []
    order = ("baseline", "rust", "control")
    with bench.fixture(12) as work:
        bench.initialize(work)
        state = work / bench.STATE
        initial = sha(state)
        expected = json.loads(bench.call(work, bench.CLI, "next"))
        bench.require(expected["step"] == "implement", "unexpected reference")
        for pair in range(20):
            for name in order[:: (-1) ** pair]:
                cli = binary if name == "rust" else bench.CLI
                reply, metrics = measure([cli, "next"], work)
                bench.require(
                    reply == expected and sha(state) == initial,
                    "reply or state diverged",
                )
                rows.append(dict(pair=pair, variant=name, **metrics))
    summary = {}
    for name in order:
        times = sorted(r["ms"] for r in rows if r["variant"] == name)
        summary[name] = dict(
            median=statistics.median(times), p95=times[math.ceil(0.95 * len(times)) - 1]
        )
    ratios = {
        name: {k: v / summary["baseline"][k] for k, v in summary[name].items()}
        for name in ("control", "rust")
    }
    noise = any(abs(r - 1) >= 0.05 for r in ratios["control"].values())
    return dict(
        reference=REF,
        host=platform.system(),
        arch=platform.machine(),
        binary_sha256=sha(binary),
        ms=summary,
        ratios=ratios,
        noisy=noise,
        rows=rows,
    )


if __name__ == "__main__":
    binary = bench.ROOT / "engine-rs/target/release/deliver-engine"
    results = [sample(binary)]
    if results[0]["noisy"]:
        results.append(sample(binary))
    print(json.dumps(results))
