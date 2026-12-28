"""Render the #97 evidence snapshot. No host configuration or rollout actions."""
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import verify97

PORTABILITY = HERE.parents[1] / "portability"
sys.path.insert(0, str(PORTABILITY))
from audit123 import verify_archived_matrix

HOSTS = {
    "claude": ("Claude Code", "терминал, чат после проверки хука"),
    "codex": ("Codex CLI", "терминал, чат после доверия к хуку"),
    "kimi": ("Kimi Code", "терминал"),
    "agy": ("Antigravity", "терминал"),
}
ROUTES = {
    "light": "patch · B",
    "spec": "minor/major · A, B",
    "prototype-first": "minor/major · spike, A, B",
    "contract-first": "major · contract, A, B",
}


def render(evidence):
    verify_archived_matrix(evidence)
    cycles = [p["cycle"] for p in evidence["platforms"].values()]
    lines = [
        "# №97 · Матрица допуска v2",
        "",
        "Все строки относятся к четырём нативным целям [№123](../../portability/final123/README.md). "
        "Для каждой действуют [общие пороги и условия остановки](README.md). "
        "Откат профиля 1 → 2 → 1 проверен для каждого клиента. "
        "Колонка активного процесса показывает дополнительное покрытие стенда.",
        "",
        "| Клиент | Версия | Маршрут | Класс и Gate | Подтверждение | Откат активного процесса | Публикация | Решение |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for key, (host, default_approval) in HOSTS.items():
        versions = {c["versions"][key] for c in cycles}
        if len(versions) != 1:
            raise ValueError(f"separate platform rows required for {host}")
        for route, gates in ROUTES.items():
            approval = default_approval
            # clients123.py creates only these two light flows. The other
            # clients are profile probes. No job demonstrates live CI recovery.
            active = "Gate B на стенде" if route == "light" and key in ("claude", "codex") else "не проверен"
            if key == "codex" and route == "light":
                baseline = verify97.load()
                verify97.verify(baseline, next(iter(versions)))
                verify97.verify_isolated(verify97.isolated(), baseline)
                verify97.verify_isolated(verify97.personal(), baseline, interactive=True, redacted=True)
                verify97.verify_receipts(verify97.receipts())
                verify97.verify_block(*verify97.block_evidence(),baseline[0])
                active = "[Gate B и имитация CI на macOS arm64](codex97.md)"
                approval = "[личный прогон tests-first в терминале](isolated97.md#личный-прогон)"
            if key == "codex" and route == "spec":
                baseline = verify97.load()
                verify97.verify(baseline, next(iter(versions)))
                verify97.verify_full(verify97.full(), baseline)
                active = "[minor, Gate B и имитация CI на macOS arm64](budget97.md#автономный-full)"
                approval = "Gate A и B через PTY на стенде"
            if key=="codex" and route in ("light","spec"):
                active += " · [две пары на локальном шлюзе](block1/README.md#локальный-шлюз-codex-cli-01800)"
            lines.append(f"| {host} | {next(iter(versions))} | {route} | {gates} | {approval} | "
                         f"{active} | вручную | эксперимент |")
    lines.extend(["", "Для Codex CLI на macOS arm64 проверены четыре контрольные попытки "
                  "с ответами стенда и семь сценариев отказа. Первый внешний CI, качество работы модели "
                  "и стоимость доставки пока не измерены. [Условия живого пилота](pilot97.md#сверка-готовности-первого-блока)."])
    return "\n".join(lines) + "\n"


def load():
    return json.loads((PORTABILITY / "final123/matrix.json").read_bytes())


if __name__ == "__main__":
    print(render(load()), end="")
