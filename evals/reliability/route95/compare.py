"""Offline baseline comparison. Never infer intake signals from later test outcomes."""
from pathlib import Path
import json
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent/"experiment93"))
from control import QUEUE, route, product


def replay():
    results = {}
    with tempfile.TemporaryDirectory() as tmp:
        for name in QUEUE:
            case, mode = name.split("-")
            current = route(case, mode)
            if current is None:
                continue
            klass, path = current.split("/")
            view = json.loads(subprocess.check_output([
                HERE.parents[2]/"bin/deliver-engine", "recommend-route",
                "--class", klass, "--route", path, "--paths", product(case)
            ], cwd=tmp))
            if not view["insufficient_data"] or current != view["recommended"]:
                raise ValueError(name)
            results[name] = current
    return results


def reviews():
    folder = HERE.parent/"review94"/"control"
    totals = {}
    for prefix in ("pilot", "block2", "block3", "block4"):
        rows = json.loads((folder/(prefix+"_results.json")).read_text())["reviews"]
        for row in rows:
            strategy = "single" if row["role"] == "combined" else "pair"
            group = totals.setdefault(strategy, dict(tokens=0, hits=set(), false=0))
            group["tokens"] += row["tokens"]
            group["hits"].update(row["hits"])
            group["false"] += row["false"]
    for group in totals.values():
        group["hits"] = sorted(group["hits"])
    return totals


if __name__ == "__main__":
    print(json.dumps(dict(routes93=replay(), reviews94=reviews()), indent=2))
