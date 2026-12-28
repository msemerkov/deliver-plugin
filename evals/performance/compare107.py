"""Cross-check and summarize the two independent arm64 series for #107."""
import json
from pathlib import Path
import re

from bench import require
from report107 import changes, fmt, load, noisy, trial, verify

HERE = Path(__file__).parent
TARGETS = ("macos-arm64", "linux-arm64")


def contract(path):
    text = path.read_text()
    require(re.findall(r"^Ran (\d+) tests", text, re.M) == ["6", "6", "15"]
            and text.splitlines().count("OK") == 3, "missing contract tests")
    counts = json.loads(text.splitlines()[-1])
    require(sum(counts.values()) == 210, "reader coverage")
    return counts


def compare(mac, linux):
    snapshots = []
    results = []
    for docs, target in zip((mac, linux), TARGETS):
        require(docs and docs[0]["target"] == target, "wrong platform")
        cases = verify(docs)
        results.append({k: trials[-1] for k, trials in cases.items()})
        snapshots.append({(doc["size"], doc["edit"]): doc["rows"][0]["reply"]
                          for doc in docs if doc["operation"] == "checkout"})
    require(snapshots[0] == snapshots[1], "platform snapshot mismatch")
    return results


def verdict(m, variant):
    if variant not in m:
        return "—"
    if noisy(m):
        return "шум"
    return "выше" if m[variant]["ms"][1] > m["python"]["ms"][1] * 1.05 else "в пределах"



def recheck(mac, docs):
    expected = {d["edit"]: d["rows"][0]["reply"] for d in mac
                if d["operation"] == "checkout" and d["size"] == 1000}
    require(docs and {d["edit"] for d in docs} == {True, False}, "incomplete recheck")
    print("\n## Отдельная перепроверка на macOS, 1 000 файлов без кеша\n")
    print("Серии не входят в основную матрицу. Время в мс, медиана / p95.\n")
    print("| Правка | Серия | Python | №121 | №106 | Контроль | Порог №121 |")
    print("|---|---:|---:|---:|---:|---:|---|")
    for edit in (False, True):
        group = [d for d in docs if d["edit"] == edit]
        require(1 <= len(group) <= 2, "wrong trial count")
        for i, d in enumerate(group, 1):
            require(all(d[k] == mac[0][k] for k in ("target", "reference", "hashes", "git", "os",
                                                    "python", "portable")), "foreign recheck")
            require(d["trial"] == i and d["operation"] == "checkout" and d["size"] == 1000
                    and d["state"] == docs[0]["state"], "wrong recheck condition")
            m = trial(d)
            require(d["rows"][0]["reply"] == expected[edit], "recheck snapshot mismatch")
            require(not noisy(m) or len(group) == 2, "missing recheck repeat")
            print("|", "да" if edit else "нет", "|", i, "|",
                  " | ".join(fmt(v["ms"]) for v in m.values()), "|", verdict(m, "portable"), "|")


def comparison(root=HERE):
    folders = [root / "macos107", root / "linux107"]
    require(contract(folders[0]/"contract.txt") == contract(folders[1]/"contract.txt"),
            "different contract coverage")
    samples = [load(path/"arm64.jsonl") for path in folders]
    results = compare(*samples)
    print("# №107. Сравнение на arm64\n")
    print("Отклонения от Python 2.8.0 на той же платформе в процентах, медиана / p95.")
    print("Отрицательное значение означает сокращение времени. Взята последняя")
    print("серия для каждого условия. Шум — отклонение медианы или p95 контроля")
    print("от базы на 5% и более. В этом случае решение по порогу остаётся открытым.")
    print("«Выше» означает рост p95 более чем на 5% при стабильном контроле.\n")
    print("| Платформа | Серий | Наблюдений | Снимков | В пределах №121 | Выше №121 | Шум |")
    print("|---|---:|---:|---:|---:|---:|---:|")
    for name, docs, result in zip(TARGETS, samples, results):
        total = sum(len(d["rows"]) for d in docs)
        snapshots = sum(len(d["rows"]) for d in docs if d["operation"] in ("checkout", "inspect"))
        labels = [verdict(m, "portable") for m in result.values()]
        print(f"| {name} | {len(docs)} | {total} | {snapshots} | {labels.count('в пределах')} | "
              f"{labels.count('выше')} | {labels.count('шум')} |")
    for variant, name in (("portable", "Автономный Python"), ("rust", "Читатель Rust")):
        print(f"\n## {name}\n")
        print("| Операция | Файлов | Правка | macOS | Порог | Linux | Порог |")
        print("|---|---:|---|---:|---|---:|---|")
        for key in results[0]:
            op, size, edit = key
            cells = []
            for result in results:
                m = result[key]
                cells.extend([fmt(changes(m, variant)) if variant in m else "—", verdict(m, variant)])
            print("|", op, "|", size, "|", "да" if edit else "нет", "|", " | ".join(cells), "|")

    recheck(samples[0], load(folders[0]/"recheck.jsonl"))


if __name__ == "__main__":
    comparison()
