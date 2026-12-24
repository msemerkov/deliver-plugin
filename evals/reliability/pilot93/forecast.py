"""Offline planning only. Read the existing pilot and emit a JSON forecast."""
import csv
import json
from collections import Counter
from pathlib import Path
from statistics import mean

HERE = Path(__file__).resolve().parent
# One triple per wave. Reverse the order of P and F on alternate rows.
WAVES = [
    "14 02 03 10 09 06 15 18 24 27",
    "04 13 01 11 19 16 20 23 26 29",
    "05 07 12 22 17 21 28 25 08 30",
]
TRIPLES = {"14": "LPF", "13": "FLP", "17": "PFL"}


def forecast():
    with (HERE / "tasks.tsv").open() as stream:
        tasks = {r["id"]: r for r in csv.DictReader(stream, delimiter="\t")}
    pilot = json.loads((HERE / "final.json").read_text())
    roles = pilot["roles"]
    plain = pilot["role_tokens_by_mode"]["plain"] / 3
    light = pilot["role_tokens_by_mode"]["light"] / 2
    full = pilot["role_tokens_by_mode"]["full"] / 3
    lead = mean(roles["/root/full" + i]["total"] for i in ("13", "17", "20"))
    root = roles["root"]["total"] / len(pilot["attempts"])
    assert set(TRIPLES) == {k for k, t in tasks.items() if t["light"] == "yes"}
    rows = []
    for wave, ids in enumerate(WAVES, 1):
        for j, key in enumerate(ids.split()):
            order = TRIPLES.get(key, "FP" if j % 2 else "PF")
            rows.append((wave, key, tasks[key]["size"], order))
    assert len(rows) == len(tasks) == 30 and set(tasks) == {r[1] for r in rows}
    assert Counter("".join(r[3] for r in rows)) == dict(P=30, F=30, L=3)
    assert sum(r[3].index("P") < r[3].index("F") for r in rows) == 15
    scenarios = {}
    for name, root_per_run, lead_factor, weights in [
        ("unchanged", root, 1, dict(S=1, M=1.35, L=2)),
        ("target", 120000, .8, dict(S=1, M=1.35, L=2)),
        ("stress", 200000, 1, dict(S=1, M=1.6, L=2.5)),
    ]:
        waves = []
        for wave in range(1, 4):
            costs = Counter()
            for w, key, size, order in rows:
                if w != wave:
                    continue
                weight = weights[size]
                costs.update(root=root_per_run * len(order), lead=lead * lead_factor * weight,
                             plain=plain * weight, full_workers=(full - lead) * weight,
                             light=light if "L" in order else 0, setup=100000,
                             audit=50000 * len(order), extra_reviews=180000 if size == "L" else 0)
            waves.append(costs)
        totals = sum(waves, Counter())
        scenarios[name] = dict(parts={k: round(v) for k, v in totals.items()},
                               waves=[round(sum(c.values())) for c in waves],
                               total=round(sum(totals.values())))
    return dict(plan=rows, scenarios=scenarios)


if __name__ == "__main__":
    print(json.dumps(forecast(), indent=2))
