"""Validate the storage control and split file and directory barriers."""
from collections import defaultdict
import json
from pathlib import Path
import sys

from bench import require, summary

NAMES = {"base": "2.7.0", "prior": "До изменений", "input": "После изменений"}
ORDER = ["file", "state.json", "directory", "file", "progress.json", "directory", "file", "metrics"]


def validate(doc):
    media, engines = doc["media"], doc["engines"]
    require(media["/dev/shm"] == "tmpfs" and media["/tmp"] != "tmpfs", "wrong media")
    require(list(engines) == list(NAMES) and len(set(engines.values())) == 3, "wrong engines")
    rows = defaultdict(list)
    require(len(doc["runs"]) == 120, "missing samples")
    expected = [(i, path, name) for i in range(20)
                for j, path in enumerate(list(media)[::(-1 if i % 2 else 1)])
                for name in list(engines)[::(-1 if (i // 2 + j) % 2 else 1)]]
    for run, key in zip(doc["runs"], expected):
        require((run["pair"], run["folder"], run["version"]) == key, "wrong order")
        events = run["io"]
        require([name for name, ms in events] == ORDER * 5, "commit sequence changed")
        require(all(ms >= 0 for name, ms in events), "negative duration")
        files = sum(ms for name, ms in events if name == "file")
        dirs = sum(ms for name, ms in events if name == "directory")
        renames = sum(ms for name, ms in events if name not in ("file", "directory"))
        rest = run["engine_ms"] - files - dirs - renames
        require(rest > 0, "invalid engine duration")
        rows[key[1]].append(dict(operation=key[2], size=12, edit=True, ms=run["engine_ms"],
                                 files=files, dirs=dirs, renames=renames, rest=rest))
    return {folder: {row["operation"]: row for row in summary(data)} for folder, data in rows.items()}


def render(doc):
    groups = validate(doc)
    print("# Задержки записи в Linux · №103\n")
    print("По 20 проходов каждой версии на каждом носителе. Медиана / p95 в мс. "
          "Из времени до Gate B исключены две тестовые команды. [Методика](README.md#дисковые-задержки-103).\n")
    print("| Носитель | Версия | До Gate B | Синхронизация файлов | Каталогов | Замены | Остальное |")
    print("|---|---|---:|---:|---:|---:|---:|")
    for folder, data in groups.items():
        for label, title in NAMES.items():
            row = data[label]
            values = [f"{row[k]['median']:.2f} / {row[k]['p95']:.2f}"
                      for k in ("ms", "files", "dirs", "renames", "rest")]
            print(f"| {doc['media'][folder]} | {title} | " + " | ".join(values) + " |")
    print(f"\nРазность медиан до Gate B между {doc['media']['/tmp']} и tmpfs\n")
    for label, title in NAMES.items():
        delta = groups["/tmp"][label]["ms"]["median"] - groups["/dev/shm"][label]["ms"]["median"]
        print(f"- {title} — {delta:.2f} мс.")


if __name__ == "__main__":
    render(json.loads(Path(sys.argv[1]).read_text()))
