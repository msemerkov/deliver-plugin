"""Recompute strategy metrics from the anonymized, adjudicated block results."""
from collections import defaultdict
import json
from pathlib import Path

import prepare

HERE = Path(__file__).resolve().parent
A, B, C = prepare.ROLES


def compare(*blocks):
    cases = prepare.frozen()["cases"]
    groups = defaultdict(dict)
    for block in blocks:
        prepare.require(sum(r["tokens"] for r in block["reviews"]) == block["usage"]["total"],
                        "token mismatch")
        for r in block["reviews"]:
            group = groups[r["case"]]
            prepare.require(r["role"] not in group, "repeated assignment")
            group[r["role"]] = r
            truth = {f["id"] for f in cases[r["case"]]["faults"]}
            found = set(r["hits"])
            prepare.require(found <= truth and set(r["missed"]) == truth-found,
                            "labels outside the frozen key")
    prepare.require(all(set(g) == {A,B,C} for g in groups.values()), "incomplete triple")
    truth_count = sum(len(cases[k]["faults"]) for k in groups)
    result = {}
    for label, roles in (("A",[A]), ("B",[B]), ("C",[C]), ("B+C",[B,C])):
        rows = [g[role] for g in groups.values() for role in roles]
        unique = {hit for row in rows for hit in row["hits"]}
        tokens = sum(row["tokens"] for row in rows)
        result[label] = dict(
            tokens=tokens, cli_ms=sum(row["ms"] for row in rows),
            wall_s=round(sum(row["wall_seconds"] for row in rows),3),
            ideal_parallel_ms=sum(max(g[role]["ms"] for role in roles) for g in groups.values()),
            unique=len(unique), missed=truth_count-len(unique),
            duplicate=sum(len(row["hits"])+row["duplicate"] for row in rows)-len(unique),
            false=sum(row["false"] for row in rows), extra=sum(row["extra"] for row in rows),
            unresolved=sum(row["unresolved"] for row in rows),
            tokens_per_hit=round(tokens/len(unique),2) if unique else None)
    return result


def summary(folder=HERE):
    blocks = {}
    for name, file in (("pilot", "pilot_results.json"), ("second", "block2_results.json"),
                       ("third", "block3_results.json"), ("fourth", "block4_results.json")):
        path = folder / file
        if name in ("third", "fourth") and not path.exists():
            break
        blocks[name] = json.loads(path.read_text())
    result = {name: compare(block) for name, block in blocks.items()}
    result["cumulative"] = compare(*blocks.values())
    cases = prepare.frozen()["cases"]
    by_size = defaultdict(list)
    for block in blocks.values():
        for row in block["reviews"]:
            by_size[cases[row["case"]]["size"]].append(row)
    result["by_size"] = {
        size: compare(dict(reviews=rows, usage=dict(total=sum(r["tokens"] for r in rows))))
        for size, rows in by_size.items()
    }
    return result


if __name__ == "__main__":
    print(json.dumps(summary(), indent=2))
