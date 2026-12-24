"""Profile one fresh process per CLI operation. Keep profiling out of paired timings."""
import json
from pathlib import Path
from statistics import median
import sys
from unittest.mock import patch

import bench


def profile():
    rows = []
    probe = bench.probe

    def capture(work, op, *args, **kwargs):
        stats, result = probe(work, op, *args, **kwargs)
        stats = stats.copy()
        stats["operation"] = "init" if args[0] == "init" else args[args.index("--id") + 1]
        stats["startup_ms"] = stats["process_ms"] - stats["ms"] - stats["import_ms"]
        stats["local_ms"] = stats["ms"] - sum(stats[k] for k in ("git_ms", "test_ms", "other_ms"))
        rows.append(stats)
        return stats, result

    with patch.object(bench, "probe", capture):
        bench.flow()
    return rows


def render(path, title):
    runs = json.loads(path.read_text())
    bench.require(len(runs) >= 20, "missing profile samples")
    for run in runs:
        bench.require([r["operation"] for r in run] == ["init", "red", "implement", "green", "review"],
                      "unexpected workflow")
    print(f"## {title} · {len(runs)} повторов\n")
    print("| Команда | Запуск и выход | Импорт CLI | Внутри команды | Git | Внешний валидатор | Без тестов |")
    print("|---|---:|---:|---:|---:|---:|---:|")
    for rows in zip(*runs):
        values = [median(r[k] for r in rows) for k in
                  ("startup_ms", "import_ms", "local_ms", "git_ms", "other_ms")]
        values.append(median(r["process_ms"] - r["test_ms"] for r in rows))
        print("| " + rows[0]["operation"] + " | " + " | ".join(f"{n:.2f}" for n in values) + " |")
    total = median(sum(r["process_ms"] - r["test_ms"] for r in run) for run in runs)
    print(f"\nМедиана до Gate B без тестов — {total:.2f} мс.")


if __name__ == "__main__":
    if len(sys.argv) == 3:
        print("# Профиль Linux · №103\n")
        print("Медианы в миллисекундах. Сумма медиан может отличаться от медианы суммы. "
              "Время внутри команды включает поздние импорты, запись на диск и встроенную "
              "проверку отчёта. В колонке запуска учтена также работа измерителя вне CLI.\n")
        render(Path(sys.argv[1]), "До оптимизации")
        print()
        render(Path(sys.argv[2]), "После оптимизации")
    else:
        print(json.dumps([profile() for _ in range(int(sys.argv[1]))]))
