"""Measure one extra read at the same RED/implementation boundary of #102."""
import json
from pathlib import Path
import tempfile

import bench
from operations107 import timed
from paired107 import REF, ORDER, normalize, prepare, sha
from report107 import noisy, trial


def resume(tmp, reference):
    name, hashes, base, portable, commands = prepare(tmp, reference)
    for attempt in (1, 2):
        doc = dict(target=name, reference=REF, hashes=hashes, operation="resume", trial=attempt,
                   rows=[], routes=[])
        for n in range(20):
            parts = {}
            def runner(work, *args):
                reply, cost = timed([commands["portable"][0], *args], work)
                step = "init" if args[0] == "init" else args[-1]
                parts[step] = cost
                if step == "red":
                    original = sha(work/bench.STATE)
                    for variant in ORDER[::(-1)**n]:
                        value, stats = timed(commands[variant], work)
                        bench.require(value["flow_id"] == reply["flow_id"] and
                                      value["revision"] == reply["revision"] and
                                      sha(work/bench.STATE) == original, "wrong or altered state")
                        key = normalize(value, portable if variant == "portable" else base)
                        doc["rows"].append(dict(pair=n, variant=variant, reply=key, **stats))
                return reply
            state = bench.flow(runner=runner)
            bench.require(state["revision"] == 4, "incomplete route")
            doc["routes"].append(dict(pair=n, parts=parts, reply="gate_b/waiting/4"))
        metrics = trial(doc)
        print(json.dumps(doc), flush=True)
        if not noisy(metrics):
            break


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        resume(Path(tmp).resolve(), Path("reference.tar"))
