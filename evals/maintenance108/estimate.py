"""Rebuild the #108 worksheet from local inputs. Ranges are planning assumptions."""
import ast
import json
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[2]
GROUPS = [
    ("CLI, состояние, проверки, совместимость next", "steps mode next status evidence matrix doctor preflight git-check", (80, 144)),
    ("Профиль, запуск, переходы, согласования, восстановление", "init migrate profile extend-budget resume set-default event review-main run", (160, 288)),
    ("Публикация, CI, сверка с двумя платформами", "ship reconcile watchdog", (96, 176)),
    ("Контекст, анализ, журналы и рекомендации", "recommend-route prune-logs analyze sync-chat handoff read", (64, 112)),
]
# Incremental hours relative to maintaining 2.8, excluding ordinary product work.
COMMON = [("Клиенты, хуки и допуск отчётов", (32, 64)),
          ("Матрица платформ, проверка v2, №101 и p95", (24, 48)),
          ("Версии, переключение, восстановление и документация", (24, 40))]
PYTHON = [("Сборка CPython, лицензии и проверка происхождения", (16, 32)),
          ("Точки входа и замена текстовых подстановок", (16, 32))]
HYBRID = [("Сборка и доставка читателя", (16, 32)),
          ("Выбор реализации, согласование версий и сверка ответов", (32, 64))]
RUST = [("Сборка полного бинарника и зависимости", (24, 48)),
        ("Метрики, линтер, объединение, валидация и адаптеры", (80, 144)),
        ("Параллельная проверка записи и аварийного отката", (48, 96))]
OPTIONS = [
    ("№121", COMMON + PYTHON, (4, 8), (8, 16)),
    ("№121 + №106", COMMON + PYTHON + HYBRID, (8, 16), (12, 24)),
    ("Полный Rust", COMMON + RUST + [(name, hours) for name, _, hours in GROUPS],
     (6, 12), (8, 20)),
]


def inventory():
    tree = ast.parse((ROOT / "lib/deliver_engine/cli.py").read_text())
    commands = next(ast.literal_eval(n.value) for n in tree.body
                    if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)
                    and n.targets[0].id == "COMMANDS")
    assigned = [cmd for _, names, _ in GROUPS for cmd in names.split()]
    if sorted(commands) != sorted(assigned) or len(set(assigned)) != len(assigned):
        raise ValueError("Update the migration breakdown for cli.COMMANDS")
    return len(commands)


def history():
    values = []
    for block in (13, 17, 14):
        path = ROOT / f"evals/reliability/stages96/block{block}_results.json"
        report = json.loads(path.read_text())
        for key in "ABD":
            role = report["variants"][key]["roles"]["R"]
            if role["total"] != role["new"] + role["cached"] + role["output"]:
                raise ValueError((block, key))
            values.append(role["total"])
    return values


def span(pair):
    return f"{pair[0]}–{pair[1]}"


def main():
    print("# №108. Расчёт по [допущениям](README.md)\n")
    print(f"## Перенос {inventory()} команд в Rust\n")
    for title, names, bounds in GROUPS:
        print(f"- {title} ({span(bounds)} ч) — " + ", ".join(f"`{x}`" for x in names.split()))
    print("\n## Дополнительные разовые работы, человеко-часы")
    for title, tasks in [("Общие", COMMON), ("№121 и гибрид", PYTHON),
                         ("Только гибрид", HYBRID), ("Полный Rust сверх команд", RUST)]:
        print(f"\n### {title}\n")
        for task, bounds in tasks:
            print(f"- {task} — {span(bounds)}")
    print("\n## Сценарий четырёх релизов и двух обновлений зависимостей за год\n")
    print("| Вариант | Перенос | Релиз | Обновление | Год поддержки | Первый год с переносом |")
    print("|---|---:|---:|---:|---:|---:|")
    for name, tasks, release, update in OPTIONS:
        once = [sum(pair[i] for _, pair in tasks) for i in range(2)]
        ongoing = [4 * release[i] + 2 * update[i] for i in range(2)]
        year = [once[i] + ongoing[i] for i in range(2)]
        print("|", name, "|", " | ".join(map(span, (once, release, update, ongoing, year))), "|")
    tokens = history()
    print("\n## Расход №96, роль R в A, B, D по порядку блоков 13, 17, 14\n")
    print(", ".join(map(str, tokens)) + f". Медиана {median(tokens)}, максимум {max(tokens)}.")


if __name__ == "__main__":
    main()
