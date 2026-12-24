"""Validate #103 sample order, #101 outcomes and optional component runs."""
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys

from bench import require, summary

PRIMARY = ("base", "current", "control")
STAGES = {"pre": "После №86", "git": "Git и JSON", "imports": "Отложенные импорты",
          "parser": "Выборочный парсер", "lazy": "Лёгкие запросы и next", "shared": "Общий снимок run",
          "initial": "До профилирования", "schema": "Проверка отчёта в процессе",
          "deferred": "Разделение метрик и зависимостей", "hot": "Типы и представление",
          "compact": "Загрузка по шагам и сериализация",
          "prior": "До проверки дисковых задержек", "dispatch": "Разбор стандартных команд",
          "modules": "Зависимости по команде", "current": "Итоговый вариант"}


def validate(doc):
    engines = doc["engines"]
    require(engines["base"] == engines["control"] != engines["current"], "wrong versions")
    extra = [name for name in engines if name not in PRIMARY]
    width = len(engines)
    require(len(doc["runs"]) >= 20 * width and len(doc["runs"]) % width == 0, "missing pairs")
    groups = defaultdict(list)
    contract = None
    validators = {}
    for pos, run in enumerate(doc["runs"]):
        i, k = divmod(pos, width)
        order = ["base", "current", "control", *extra] if i % 2 == 0 else [
            "current", "base", "control", *reversed(extra)]
        label = run["version"]
        require(run["pair"] == i and label == order[k], "version order")
        samples = run["samples"]
        counts = Counter(s["operation"] for s in samples)
        for key in ("gate_b", "cold_next", "mode", "next"):
            require(counts.pop(key, None) == 1, "incomplete sample")
        if label in PRIMARY:
            if contract is None:
                contract = counts
            require(counts == contract and len({k.split("/")[0] for k in counts}) == 6
                    and sum(counts.values()) == 27, "contract mismatch")
        else:
            require(not counts, "unexpected contract")
        for sample in samples:
            require(sample["ms"] > 0, "invalid duration")
            if sample["operation"] == "gate_b":
                require(sample["test_calls"] == 2 and sample["cli_calls"] == 5
                        and (sample["other_calls"], sample.get("review_schema_loaded", 0))
                        in ((1, 0), (0, 1)), "incomplete flow")
                validator = sample["other_calls"]
                require(validators.setdefault(engines[label], validator) == validator, "validator changed")
                sample = dict(sample, children=sample["git_calls"] + sample["test_calls"] + sample["other_calls"])
            groups[label].append(sample)
    return {name: {r["operation"]: r for r in summary(rows)} for name, rows in groups.items()}


def delta(a, b):
    return 100 * (a / b - 1)


def render(doc):
    index = validate(doc)
    print(f"## {doc['system']} · {doc['arch']} · Python {doc['python']} · {doc['git']}\n")
    print(f"Пар на вариант — {index['base']['cold_next']['n']}.\n")
    print("| Метрика | 2.7.0 | №103 | Изменение | Контроль 2.7.0 |")
    print("|---|---:|---:|---:|---:|")
    for title, op, field in (("Холодный next", "cold_next", "ms"), ("До Gate B", "gate_b", "ms"),
                             ("Без тестовых команд", "gate_b", "engine_ms"), ("Время Git", "gate_b", "git_ms"),
                             ("Прямые дочерние процессы", "gate_b", "children"),
                             ("Вызовы Git", "gate_b", "git_calls"), ("Разбор состояния в mode", "mode", "state_parses")):
        values = [index[v][op][field] for v in PRIMARY]
        change = delta(values[1]["median"], values[0]["median"])
        base, new, control = [f"{v['median']:.2f} / {v['p95']:.2f}" for v in values]
        print(f"| {title} | {base} | {new} | {change:+.1f}% | {control} |")
    print("\nМедианы по промежуточным версиям\n")
    print("| Версия | next | mode | Git до Gate B | Импорт CLI × 5 | До Gate B без тестов |")
    print("|---|---:|---:|---:|---:|---:|")
    for name in STAGES:
        if name in index:
            row = index[name]
            gate = row["gate_b"]
            print(f"| {STAGES[name]} | {row['cold_next']['ms']['median']:.2f} "
                  f"| {row['mode']['process_ms']['median']:.2f} | {gate['git_calls']['median']:.0f} "
                  f"| {gate['import_ms']['median']:.2f} | {gate['engine_ms']['median']:.2f} |")
    print("\nПроверка p95 по командам №101\n")
    print("| Сценарий и команда | 2.7.0 | №103 | Изменение | Контроль 2.7.0 |")
    print("|---|---:|---:|---:|---:|")
    for key in sorted(index["base"]):
        if not key.startswith("test_"):
            continue
        base, new, control = (index[v][key]["ms"]["p95"] for v in PRIMARY)
        print(f"| `{key.removeprefix('test_')}` | {base:.2f} | {new:.2f} | {delta(new,base):+.1f}% | {control:.2f} |")
    print("\nСценарии с ростом p95 более чем на 5% по сравнению с 2.7.0\n")
    for label, title in (("current", "Проверяемая версия"), ("control", "Повтор 2.7.0")):
        changes = [delta(index[label][key]["ms"]["p95"], row["ms"]["p95"])
                   for key, row in index["base"].items() if key.startswith("test_")]
        print(f"- {title} — {sum(v > 5 for v in changes)} из {len(changes)}. "
              f"Максимальное изменение {max(changes):+.1f}%.")


if __name__ == "__main__":
    docs = [json.loads(Path(path).read_text()) for path in sys.argv[1:]]
    require(docs and all(d["engines"] == docs[0]["engines"] for d in docs), "inconsistent engines")
    print("# Затраты CLI · №103\n")
    print("Время в миллисекундах. В основной таблице указаны медиана / p95 и изменение медианы. "
          "[Методика](README.md#сравнение-cli-103).\n")
    for i, doc in enumerate(docs):
        if i:
            print()
        render(doc)
