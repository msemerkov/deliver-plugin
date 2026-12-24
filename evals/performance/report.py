"""Validate matching #85/#102 runs and render the report without paths or IDs."""
import argparse
import json
from pathlib import Path
import subprocess

from bench import ROOT, require, summary


def instructions(ref):
    def size(name):
        return len(subprocess.check_output(["git", "show", f"{ref}:{name}"], cwd=ROOT))

    initial = size("skills/deliver/SKILL.md") + size("docs/engine.md")
    shared = initial + size("docs/operations.md")
    light = shared + size("agents/deliver-correctness-reviewer.md")
    major = light + sum(size(f"agents/deliver-{role}.md")
                        for role in ("spec-reviewer", "tester", "implementer", "code-reviewer"))
    return initial, light, major


def validate(trees, cli):
    for field in ("system", "kernel", "arch", "revision", "python", "git"):
        require(trees[field] == cli[field], f"environment mismatch: {field}")
    for doc in (trees, cli):
        require(doc["summary"] == summary(doc["samples"]), "summary mismatch")
    index = {(r["operation"], r["size"], r["edit"]): r for r in trees["summary"]}
    require(trees["summary"] and cli["summary"], "empty benchmark")
    n = trees["summary"][0]["n"]
    for size in (1000, 10000, 100000):
        for op in ("checkout", "inspect", "run", "publication", "load", "persist"):
            for edit in ([False] if op in ("load", "persist") else [False, True]):
                require(index[op, size, edit]["n"] == n, "missing tree sample")
    scenarios = {r["operation"]: r for r in cli["summary"]}
    for op in ("cold_next", "profile_next", "gate_b", "test_stale_approval/preflight/stale_snapshot",
               "test_replay/event/duplicate", "test_invalid_state/next/state_checksum_mismatch"):
        require(scenarios[op]["n"] == n, f"missing CLI sample: {op}")
    return index, scenarios, n


def pair(row, field="ms", divisor=1):
    return " / ".join(f'{row[field][stat]/divisor:.2f}' for stat in ("median", "p95"))


def render(trees, cli):
    index, scenarios, n = validate(trees, cli)
    label = "macOS" if trees["system"] == "Darwin" else trees["system"]
    print(f"## {label} · {trees['kernel']} · {trees['arch']}\n")
    print(f"Python {trees['python']}, {trees['git']}. Повторов на вариант — {n}.\n")
    print("| Файлов | Правка | checkout | inspect | run | Снимок публикации |")
    print("|---:|---|---:|---:|---:|---:|")
    for size in (1000, 10000, 100000):
        for edit in (False, True):
            cells = [pair(index[op, size, edit]) for op in ("checkout", "inspect", "run", "publication")]
            print(f"| {size} | {'да' if edit else 'нет'} | " + " | ".join(cells) + " |")
    print("\n| Файлов | Чтение состояния | Запись состояния | JSON, МиБ | Хеширование inspect, МиБ | Пик RSS run, МиБ |")
    print("|---:|---:|---:|---:|---:|---:|")
    for size in (1000, 10000, 100000):
        load = index["load", size, False]
        cells = [pair(load), pair(index["persist", size, False]), pair(load, "state_bytes", 2**20),
                 pair(index["inspect", size, False], "read_bytes", 2**20),
                 pair(index["run", size, False], "rss_bytes", 2**20)]
        print(f"| {size} | " + " | ".join(cells) + " |")
    print("\n| Метрика | Медиана / p95 |\n|---|---:|")
    print(f'| Новый процесс next | {pair(scenarios["cold_next"])} |')
    print(f'| Импорт CLI в отдельном процессе | {pair(scenarios["profile_next"], "import_ms")} |')
    gate = scenarios["gate_b"]
    for field, name in (("ms", "До Gate B"), ("engine_ms", "Без тестовых команд"),
                        ("git_ms", "Git"), ("test_ms", "Тестовые команды"),
                        ("import_ms", "Импорт CLI за пять запусков"), ("other_ms", "Прочие команды")):
        print(f"| {name} | {pair(gate, field)} |")
    for field in ("git_calls", "test_calls", "other_calls"):
        print(f"| {field} | {pair(gate, field)} |")
    print(f'| Наибольший RSS одного запуска, МиБ | {pair(gate, "rss_bytes", 2**20)} |\n')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    docs = [json.loads((args.folder/f"{key}.json").read_text())
            for key in ("mac", "mac-cli", "linux", "linux-cli")]
    ref, = {doc["revision"] for doc in docs}
    require([docs[i]["system"] for i in (0, 2)] == ["Darwin", "Linux"], "unexpected platforms")
    for offset in (0, 2):
        validate(*docs[offset:offset+2])
    print(f"# №85 и №102 · {ref[:7]}\n")
    print("Время в миллисекундах, в каждой ячейке медиана / p95. "
          "При пяти повторах p95 совпадает с максимумом. [Методика и ограничения](README.md).\n")
    render(*docs[:2])
    render(*docs[2:])
    print("## Объём инструкций, байты UTF-8\n")
    print("Статическая оценка для одного чтения каждого файла по [описанной схеме](README.md).\n")
    print("| Версия | Старт light и major | Всего light | Всего major/spec |\n|---|---:|---:|---:|")
    for rev in ("487fdd917c477c323d9fa52f589e774f2c1fc2e0", ref):
        print(f"| {rev[:7]} | " + " | ".join(map(str, instructions(rev))) + " |")


if __name__ == "__main__":
    main()
