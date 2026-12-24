"""Validate the paired inspect samples and render the #86 report."""
import json
from pathlib import Path
import sys

from bench import require, summary
from report import pair


def validate(doc):
    rows = doc["samples"]
    require(doc["baseline"] != doc["candidate"], "identical engines")
    require(len(rows) >= 20 * 6 and len(rows) % 6 == 0, "missing pairs")
    require(summary(rows) == doc["summary"], "summary mismatch")
    for pos, row in enumerate(rows):
        i, offset = divmod(pos, 6)
        order = ["baseline", "candidate", "control"]
        if i % 2:
            order[:2] = reversed(order[:2])
        require(row["size"] == 100000 and row["operation"] == order[offset % 3], "wrong version order")
        require(row["edit"] is bool((offset // 3 + i) % 2), "wrong edit order")
        require(row["ms"] > 0 and row["rss_bytes"] > 0, "invalid sample")
        if row["operation"] != "candidate":
            require(row["read_bytes"] == 2 * row["size"] * 64, "full read missing")
    return {(r["operation"], r["edit"]): r for r in doc["summary"]}


def render(docs):
    require({d["system"] for d in docs} == {"Darwin", "Linux"}, "need both platforms")
    for key in ("baseline", "candidate"):
        require(len({d[key] for d in docs}) == 1, "engine changed")
    print("# Повторная проверка 100 тысяч файлов · №86\n")
    print("Время inspect в миллисекундах, медиана / p95. Контроль повторяет 2.7.0. "
          "Изменения рассчитаны по медианам относительно 2.7.0. "
          "[Методика](README.md#повторная-проверка-86).\n")
    for doc in docs:
        index = validate(doc)
        print(f"## {doc['system']} · {doc['kernel']} · {doc['arch']}\n")
        print(f"Python {doc['python']}, {doc['git']}. Пар на вариант — {len(doc['samples'])//6}. "
              f"Кеш — {doc['cache_bytes']} байт.\n")
        print("| Правка | 2.7.0 | №86 | Изменение | Контроль | Шум | Прочитано №86, байт |")
        print("|---|---:|---:|---:|---:|---:|---:|")
        for edit in (False, True):
            base, new, control = (index[k, edit] for k in ("baseline", "candidate", "control"))
            def change(row):
                return 100 * (row["ms"]["median"] / base["ms"]["median"] - 1)
            print(f"| {'да' if edit else 'нет'} | {pair(base)} | {pair(new)} | {change(new):+.1f}% "
                  f"| {pair(control)} | {change(control):+.1f}% | {new['read_bytes']['median']:.0f} |")
        rss = [index[label, False]["rss_bytes"]["median"] / 2**20 for label in ("baseline", "candidate")]
        print(f"\nМедиана пика RSS для чистого дерева — {rss[0]:.1f} МиБ у 2.7.0 и {rss[1]:.1f} МиБ у №86.\n")


if __name__ == "__main__":
    render([json.loads(Path(name).read_text()) for name in sys.argv[1:]])
