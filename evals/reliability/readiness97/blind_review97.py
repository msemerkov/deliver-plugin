"""Private controller adapter for validated offline reviewer reports only."""
from dataclasses import dataclass
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import batch97
import blind97
import prepare97
import review97
import score97


@dataclass(frozen=True)
class Evidence:
    key: tuple
    files: tuple
    claims: tuple
    commitment: str
    verdict: str
    flow: str


def capture(work, pair, arm, view, collected):
    """Run immediately after collect, while the engine is still on review."""
    request, fields, name, files = review97.capture(work, pair, arm, view)
    raw = batch97.read(work, name)
    expected = dict(fields, reviewer=review97.ROLE)
    verdict, issues = review97.decode(raw, expected)
    if blind97.digest(collected) != blind97.digest(dict(expected, verdict=verdict, issues=issues)):
        raise ValueError("review changed after collection")
    claims = []
    for issue in issues:
        # Project only the known fixture. A free-text report needs separate review.
        if (issue["location"] != f"test_{pair}.py:1" or issue["rule"] != "fixture"
                or issue["summary"] != "Synthetic finding" or issue["fix"] != "Adjust fixture"):
            raise ValueError("unmapped fixture finding")
        claims.append("C1")
    product = f"deliver_engine/{prepare97.PAIRS[pair][0]}.py"
    selected = tuple((path, files[path]) for path in (product, f"test_{pair}.py"))
    if (review97.capture(work, pair, arm, view)[0] != request or batch97.read(work, name) != raw):
        raise ValueError("changed review binding")
    return Evidence((pair, arm), selected, tuple(claims),
                    blind97.digest([request, batch97.digest(raw)]), verdict, fields["flow_id"])


def start(evidence):
    records = list(evidence)
    if ([r.key for r in records] != list(score97.ORDER)
            or len({r.commitment for r in records}) != len(records)
            or any(r.verdict != "NO_OBJECTIONS" for r in records)):
        raise ValueError("incomplete or blocked rehearsal")
    return blind97.Round({r.key: dict(r.files) for r in records},
                         {r.key: r.claims for r in records},
                         commitments={r.key: r.commitment for r in records})


def rehearse():
    import block97

    records = []
    times = block97.run(reviews=records)
    session = start(records)
    for labels in ({}, []):
        session.submit([blind97.answer(p, labels) for p in session.packets()])
    report = session.reveal(times)
    if any(v["missed_rate"] is not None or v["false_rate"] is not None
           for v in report["arms"].values()):
        raise ValueError("unexpected review statistics")
    return report


if __name__ == "__main__":
    import argparse
    import contextlib
    import io
    import json

    parser = argparse.ArgumentParser()
    parser.add_argument("--summary", action="store_true")
    if parser.parse_args().summary:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            summary = rehearse()
        expected = (prepare97.SOURCE / "rehearsal.jsonl").read_bytes()
        if out.getvalue().encode() != expected:
            raise ValueError("unexpected offline trace")
        print(json.dumps(summary, allow_nan=False))
    else:
        rehearse()
