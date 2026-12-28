"""Recompute #123 medians, nearest-rank p95 and controls from the two raw streams."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
import re

from bench import require, HERE
from operations123 import ORDER
from paired107 import REF
from report107 import CASES, STEPS, stats

TARGETS = {"macos": "Darwin-arm64", "linux": "Linux-aarch64"}
X86 = {"macos": "Darwin-x86_64", "linux": "Linux-x86_64"}
EXTRA = ("resume", 12, False)
RESULTS = HERE / "release123"
SNAPSHOTS = ("inspect", "checkout")

# SHA-256 of Git blob contents, independently of the submitted measurements.
# The offline audit runs in shallow checkouts without these historical files.
# bin/deliver-engine at deliver--v2.8.0 (REF)
REFERENCE_ENGINE = "5baf913fc8d20cced67a1af308afe8ec501fd1405ba1d2124c675e684e6e1a10"
# engine-rs/junit_script.py at c040edcc92287ecdc5b69946277cacbecb33a68e
REFERENCE_PROJECT = "470dfb3766c45e8610faa4e7358af040b3df2f0520aa040931af7e8c9b0049e7"


def metrics(rows, step=None):
    out = {}
    for variant in ORDER:
        selected = [r["parts"][step] if step else r for r in rows if r["variant"] == variant]
        out[variant] = {k: stats(selected, k) for k in ("ms", "rss_mib")}
    return out


def verdict(m):
    base, rust, control = [m[v]["ms"] for v in ORDER]
    if any(abs(c/b-1) >= .05 for c, b in zip(control, base)):
        return "шум"
    return "в допуске" if rust[1] <= base[1]*1.05 else "выше порога"


def check_rows(doc):
    op, rows = doc["operation"], doc["rows"]
    require(len(rows) == 60, "expected 20 triples")
    for pos, r in enumerate(rows):
        n, i = divmod(pos, 3)
        require(r["pair"] == n and r["variant"] == ORDER[::(-1)**n][i], "wrong order")
        require(re.fullmatch("[a-f0-9]{64}", r["reply"]), "bad digest")
        require(r["reply"] == rows[n*3 if op == "resume" else 0]["reply"], "decision mismatch")
        if op == "gate_b":
            parts = r["parts"]
            require(tuple(parts) == STEPS and r["outcome"] == "gate_b/waiting/4", "wrong route")
            require(math.isclose(r["ms"], sum(p["ms"] for p in parts.values()), rel_tol=1e-14)
                    and r["rss_mib"] == max(p["rss_mib"] for p in parts.values()), "invalid total")
    values = {op: metrics(rows)}
    if op == "gate_b":
        values.update({s: metrics(rows, s) for s in STEPS})
    return values


def evidence(lines):
    counts = [int(m[1]) for line in lines if (m := re.fullmatch(r"Ran (\d+) tests in [0-9.]+s", line))]
    require(counts == [6, 6, 15] and lines.count("OK") == 3, "missing #101 or v2 replay")
    package, = [json.loads(line) for line in lines if line.startswith('{"deliver-engine"')]
    return package


def verify(name, docs, package, targets=TARGETS):
    require(docs and docs[0]["target"] == targets[name], "wrong target")
    expected = dict(python=REFERENCE_ENGINE, rust=package["deliver-engine"]["sha256"],
                    project=REFERENCE_PROJECT)
    require(docs[0]["hashes"] == expected, "unexpected build")
    historical = {}
    for old in map(json.loads, (HERE/(name+"107")/"arm64.jsonl").read_text().splitlines()):
        if old["operation"] in SNAPSHOTS:
            historical[old["size"], old["edit"]] = old["rows"][0]["reply"]
    cases, states, digests = {}, {}, {}
    for doc in docs:
        op, size, edit = key = (doc["operation"], doc["size"], doc["edit"])
        require(doc["reference"] == REF and all(doc[k] == docs[0][k] for k in
                ("target", "os", "python", "git", "hashes")), "mixed series")
        trials = cases.setdefault(key, [])
        require(doc["trial"] == len(trials)+1 <= 2, "wrong trial")
        trials.append(check_rows(doc))
        if op != "resume":
            digest = doc["rows"][0]["reply"]
            require(digests.setdefault(key, digest) == digest, "trial mismatch")
        if op not in ("resume", "gate_b"):
            require(doc["cache_bytes"] == size*64 and doc["state_bytes"] > 0, "missing cache")
            identity = doc["state"], doc["cache"]
            require(states.setdefault((size, op == "checkout"), identity) == identity, "state mismatch")
        if op in SNAPSHOTS:
            require(historical[size, edit] == digest, "snapshot differs from #107")
    require(set(cases) == CASES | {EXTRA}, "missing conditions")
    for key, trials in cases.items():
        repeat = any(verdict(m) == "шум" for m in trials[0].values())
        require(len(trials) == 1 + repeat, f"invalid repeat {key}")
        if key[0] in SNAPSHOTS and key[2]:
            require(digests[key] != digests[key[:2]+(False,)], "edit not detected")
    return cases, digests


def pair(data):
    return " / ".join(f"{n:.3f}" for n in data)


def table(cases, metric):
    print("| Операция | Файлов | Правка | Серия | Python 2.8 | Rust | Контроль 2.8 | Δ p95 | Оценка времени |")
    print("|---|---:|---|---:|---:|---:|---:|---:|---|")
    for (op, size, edit), trials in cases.items():
        for i, trial in enumerate(trials, 1):
            for label, m in trial.items():
                values = " | ".join(pair(m[v][metric]) for v in ORDER)
                diff = 100*(m["rust"][metric][1]/m["python"][metric][1]-1)
                title = {"resume": "next после RED", "gate_b": "**До Gate B**"}.get(label, label)
                print(f"| {title} | {size} | {'да' if edit else 'нет'} | {i} | {values} | {diff:+.2f}% | {verdict(m)} |")


def main(results, arch="arm64"):
    targets = X86 if arch == "x86_64" else TARGETS
    platforms = {}
    for name in targets:
        docs = list(map(json.loads, (results/f"{name}.jsonl").read_text().splitlines()))
        package = evidence((results/f"{name}.txt").read_text().splitlines())
        platforms[name] = verify(name, docs, package, targets)
        if arch == "x86_64":
            contract = json.loads((results/f"{name}-contract.json").read_text())
            require(contract["host"] == targets[name].replace("-", " ") and
                    contract["binary_sha256"] == docs[0]["hashes"]["rust"],
                    "contract and performance builds differ")
    mac, linux = [platforms[k][1] for k in targets]
    require(all(v == linux[k] for k, v in mac.items() if k[0] in (*SNAPSHOTS, "gate_b")), "cross-platform mismatch")
    print(f"# №123 · Измерения release на {arch}\n")
    print("В ячейках указаны медиана и p95. Изменение p95 считается относительно Python 2.8 по исходным значениям. "
          "Оценка относится к времени. Для RSS отдельного порога нет. Для вывода используется последняя серия.\n")
    for name, (cases, _) in platforms.items():
        result = Counter(verdict(t[-1][k[0]]) for k, t in cases.items() if k != EXTRA)
        print(f"## {targets[name]}\n")
        print(f"[Наблюдения]({name}.jsonl) · [Проверки и размер]({name}.txt)\n")
        print(f"Из 16 основных условий в допуске {result['в допуске']}, выше порога {result['выше порога']}, "
              f"с шумным контролем {result['шум']}. Шаги маршрута и next после RED оценены отдельно.\n")
        for title, metric in (("Время, мс", "ms"), ("Пиковый RSS, МиБ", "rss_mib")):
            print(f"### {title}\n")
            table(cases, metric)
            print()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", nargs="?", type=Path, default=RESULTS)
    parser.add_argument("--arch", choices=("arm64", "x86_64"), default="arm64")
    args = parser.parse_args()
    main(args.results, args.arch)
