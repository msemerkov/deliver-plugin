"""Recompute #107 platform tables, rejecting missing trials, mismatches and invalid pairs."""
import json
import math
from pathlib import Path
import statistics
import sys

from bench import require
from paired107 import ORDER, REF, EVALS

STEPS = ("init", "red", "implement", "green", "review")
CASES = {("next", 12, False), ("gate_b", 12, True), ("state", 12, False),
         ("state", 100000, False)} | {(op, n, edit) for op in ("inspect", "checkout") for n in (1000, 10000, 100000)
                                     for edit in (False, True)}


def stats(rows, key):
    values = sorted(r[key] for r in rows)
    require(len(values) == 20 and all(math.isfinite(x) and x > 0 for x in values), "bad data")
    return statistics.median(values), values[18]


def trial(doc):
    rows = doc["rows"]
    route = doc["operation"] == "gate_b"
    order = tuple(v for v in ORDER if v != "rust" or not route)
    require(len(rows) == 20*len(order), "incomplete trial")
    for pos, r in enumerate(rows):
        n, i = divmod(pos, len(order))
        require(r["pair"] == n and r["variant"] == order[::(-1)**n][i], "bad pairing")
        if route:
            parts = r["parts"]
            require(all(math.isfinite(x) and x > 0 for part in parts.values()
                        for x in (part["ms"], part["rss_mib"])), "invalid step measurement")
            require(list(parts) == list(STEPS) and r["reply"] == "gate_b/waiting/4"
                    and math.isclose(math.fsum(p["ms"] for p in parts.values()), r["ms"], rel_tol=1e-14)
                    and max(p["rss_mib"] for p in parts.values()) == r["rss_mib"], "route mismatch")
    if doc["operation"] == "resume":
        require(len(doc["routes"]) == 20, "missing routes")
        for i, group in enumerate(doc["routes"]):
            require(group["pair"] == i and tuple(group["parts"]) == STEPS
                    and group["reply"] == "gate_b/waiting/4", "incomplete route")
            require(all(math.isfinite(x) and x > 0 for part in group["parts"].values()
                        for x in (part["ms"], part["rss_mib"])), "invalid resume measurement")
            require(len({r["reply"] for r in rows[i*4:i*4+4]}) == 1, "resume mismatch")
    elif not route:
        require(doc["cache_bytes"] == 64 * doc["size"] and doc["state_bytes"] > 0, "missing cache")
        require(all(len(r["reply"]) == 64 for r in rows), "missing digest")
    if doc["operation"] != "resume":
        require(len({r["reply"] for r in rows}) == 1, "reply mismatch")
    metrics = {}
    for variant in order:
        group = [r for r in rows if r["variant"] == variant]
        metrics[variant] = {key: stats(group, key) for key in ("ms", "rss_mib")}
        if route:
            for step in STEPS:
                metrics[variant][step] = stats([r["parts"][step] for r in group], "ms")
    return metrics


def changes(metrics, label):
    return [(v/b-1)*100 for v, b in zip(metrics[label]["ms"], metrics["python"]["ms"])]


def noisy(metrics):
    return any(abs(v) >= 5 for v in changes(metrics, "control"))


PLATFORMS = {
    "linux-arm64": ("aarch64-unknown-linux-gnu", "Linux", "linux107.md"),
    "macos-arm64": ("aarch64-apple-darwin", "macOS", "macos107.md"),
}


def verify(docs):
    require(docs and docs[0]["target"] in PLATFORMS, "unknown platform")
    target = docs[0]["target"]
    triple = PLATFORMS[target][0]
    expected = dict(portable=json.loads((EVALS/"portability/results121.json").read_text())
                    [triple]["sha256"],
                    rust=json.loads((EVALS/"rust/results106.json").read_text())["targets"][target]["sha256"])
    cases, states, replies = {}, {}, {}
    for doc in docs:
        key = (doc["operation"], doc["size"], doc["edit"])
        require(doc["target"] == target and doc["reference"] == REF
                and doc["hashes"] == expected, "wrong target or build")
        require(all(doc[k] == docs[0][k] for k in ("os", "python", "portable", "git")), "mixed series")
        trials = cases.setdefault(key, [])
        require(doc["trial"] == len(trials)+1 <= 2, "wrong trial")
        trials.append(trial(doc))
        if key[0] != "gate_b":
            require(states.setdefault((key[1], key[0] == "checkout"), doc["state"]) == doc["state"], "state mismatch")
            digest = doc["rows"][0]["reply"]
            require(replies.setdefault(key, digest) == digest, "trial mismatch")
    require(set(cases) == CASES, "incomplete suite")
    for key, trials in cases.items():
        require(len(trials) == 2 or not noisy(trials[0]), "missing repeat")
        if key[0] == "checkout":
            require(replies[key] == replies[("inspect", *key[1:])], "snapshot methods disagree")
        if key[0] in ("inspect", "checkout") and key[2]:
            require(replies[key] != replies[key[:2]+(False,)], "edit not detected")
    return cases


def fmt(values):
    return " / ".join(f"{v:.2f}" for v in values)


def table(cases, metric):
    print("| Операция | Файлов | Правка | Серия | Python | №121 | №106 | Контроль |")
    print("|---|---:|---|---:|---:|---:|---:|---:|")
    for (op, size, edit), trials in cases.items():
        for i, metrics in enumerate(trials, 1):
            values = [fmt(metrics[v][metric]) if v in metrics else "—" for v in ORDER]
            print("|", op, "|", size, "|", "да" if edit else "нет", "|", i, "|",
                  " | ".join(values), "|")


def report(docs):
    cases = verify(docs)
    _, platform, method = PLATFORMS[docs[0]["target"]]
    print(f"# №107. {platform} arm64\n\nМедиана / p95, 20 пар в строке. [Методика]({method})\n")
    print("## Время, мс\n")
    table(cases, "ms")
    print("\n## Пиковый RSS, МиБ\n")
    table(cases, "rss_mib")
    print("\n## Шаги до Gate B, мс\n")
    print("| Серия | Шаг | Python | №121 | Контроль |\n|---:|---|---:|---:|---:|")
    for i, metrics in enumerate(cases["gate_b", 12, True], 1):
        for step in STEPS:
            print("|", i, "|", step, "|", " | ".join(fmt(metrics[v][step])
                  for v in ("python", "portable", "control")), "|")
    print("\n## Отклонения от Python в последней серии, %\n")
    print("| Операция | Файлов | Правка | №121 | №106 | Контроль | Шум ≥5% |")
    print("|---|---:|---|---:|---:|---:|---|")
    for (op, size, edit), trials in cases.items():
        m = trials[-1]
        print("|", op, "|", size, "|", "да" if edit else "нет", "|",
              " | ".join(fmt(changes(m, v)) if v in m else "—" for v in ORDER[1:]),
              "|", "да" if noisy(m) else "нет", "|")


def resume_table(docs, baseline):
    require(len(docs) in (1, 2), "resume trial count")
    print("\n## Дополнительный next после RED, мс\n")
    print("| Серия | Операция | Python | №121 | №106 | Контроль |")
    print("|---:|---|---:|---:|---:|---:|")
    for n, doc in enumerate(docs, 1):
        require(doc["trial"] == n and doc["operation"] == "resume"
                and all(doc[k] == baseline[k] for k in ("reference", "target", "hashes")), "foreign resume")
        metrics = trial(doc)
        require(not noisy(metrics) or len(docs) == 2, "resume repeat required")
        projected = {}
        for label in ORDER:
            combined = []
            for row in doc["rows"]:
                if row["variant"] == label:
                    parts = doc["routes"][row["pair"]]["parts"]
                    combined.append(dict(ms=sum(t["ms"] for t in parts.values())+row["ms"]))
            projected[label] = stats(combined, "ms")
        print("|", n, "| next |", " | ".join(fmt(metrics[v]["ms"]) for v in ORDER), "|")
        print("|", n, "| №121 + одно чтение |", " | ".join(fmt(projected[v]) for v in ORDER), "|")


def load(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines()]


if __name__ == "__main__":
    data = load(sys.argv[1])
    report(data)
    resume_table(load(sys.argv[2]), data[0])
