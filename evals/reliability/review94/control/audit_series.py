"""Reproduce the four scored blocks from private archives, without model access."""
import argparse
from pathlib import Path

from reconcile import audit, p, read, summarize


def verify(bases):
    p.require(len(bases) == len(p.prepare.BLOCKS), "expected four blocks")
    threads, responses = set(), set()
    total = 0
    cases = p.prepare.frozen()["cases"]
    for number, base in enumerate(bases, 1):
        base = base.resolve()
        state = read(base / "state.json")
        p.require(state.get("block", 1) == number and state["model"] == p.MODEL,
                  "wrong archive or model")
        rows, usage, count = audit(base)
        p.require(threads.isdisjoint(state["threads"]) and responses.isdisjoint(state["ledger"]),
                  "session or response reused across blocks")
        threads.update(state["threads"])
        responses.update(state["ledger"])
        prefix = "pilot" if number == 1 else f"block{number}"
        result = summarize(rows, read(p.HERE / f"{prefix}_labels.json"))
        result.update(usage=usage, responses=count)
        p.require(result == read(p.HERE / f"{prefix}_results.json"), "score mismatch")
        total += usage["total"]
        for index, row in enumerate(rows, 1):
            case = cases[row["key"]]
            work = base / f"{index:02}" / "work"
            files = {f.name: f.read_text() for f in work.iterdir() if f.name != ".git"}
            repaired = files.copy()
            for fault in case["faults"]:
                name = fault["file"]
                one = files.copy()
                for copy in (one, repaired):
                    copy[name] = copy[name].replace(fault["replace"], fault["fix"])
                p.require(p.prepare.sha(one) == fault["after_fix"], "wrong individual repair")
            p.require(p.prepare.sha(repaired) == case["reference"], "wrong final repair")
    return dict(sessions=len(threads), responses=len(responses), tokens=total)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("archives", type=Path, nargs=4)
    print(verify(parser.parse_args().archives))
