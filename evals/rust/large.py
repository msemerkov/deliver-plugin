"""One correctness pass per state on #85 data. No timing conclusions."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "performance"))
import bench


def check(reader, size):
    with bench.fixture(size) as work:
        state = bench.initialize(work)
        journal = (work / bench.STATE).read_bytes()
        files = state["before"]["files"].copy()
        for case in ("initial", "edited", "damaged-cache"):
            if case == "edited":
                bench.edit_one(work)
                mode = files[bench.PRODUCT].split(":")[0]
                files[bench.PRODUCT] = mode + ":" + hashlib.sha256(b"x" * 64).hexdigest()
            if case == "damaged-cache":
                (work / bench.DATA / "fingerprints.bin").write_bytes(b"bad")
            expected = dict(snapshot=bench.digest(files), count=size)
            for args in (["snapshot"], ["snapshot", "--inspect"]):
                actual = json.loads(bench.call(work, reader, *args))
                bench.require(actual == expected, f"{case} {args} mismatch")
            bench.require((work / bench.STATE).read_bytes() == journal, "state changed")
            print(case, expected, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reader", type=Path)
    parser.add_argument("--size", type=int, default=100000)
    args = parser.parse_args()
    check(args.reader.resolve(strict=True), args.size)
