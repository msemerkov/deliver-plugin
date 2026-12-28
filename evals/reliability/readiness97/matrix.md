# №97 · Матрица допуска v2

Все строки относятся к четырём нативным целям [№123](../../portability/final123/README.md). Для каждой действуют [общие пороги и условия остановки](README.md). Откат профиля 1 → 2 → 1 проверен для каждого клиента. Колонка активного процесса показывает дополнительное покрытие стенда.

| Клиент | Версия | Маршрут | Класс и Gate | Подтверждение | Откат активного процесса | Публикация | Решение |
|---|---|---|---|---|---|---|---|
| Claude Code | 2.1.358 (Claude Code) | light | patch · B | терминал, чат после проверки хука | Gate B на стенде | вручную | эксперимент |
| Claude Code | 2.1.358 (Claude Code) | spec | minor/major · A, B | терминал, чат после проверки хука | не проверен | вручную | эксперимент |
| Claude Code | 2.1.358 (Claude Code) | prototype-first | minor/major · spike, A, B | терминал, чат после проверки хука | не проверен | вручную | эксперимент |
| Claude Code | 2.1.358 (Claude Code) | contract-first | major · contract, A, B | терминал, чат после проверки хука | не проверен | вручную | эксперимент |
| Codex CLI | codex-cli 0.180.0 | light | patch · B | [личный прогон tests-first в терминале](isolated97.md#личный-прогон) | [Gate B и имитация CI на macOS arm64](codex97.md) · [две пары на локальном шлюзе](block1/README.md#локальный-шлюз-codex-cli-01800) | вручную | эксперимент |
| Codex CLI | codex-cli 0.180.0 | spec | minor/major · A, B | Gate A и B через PTY на стенде | [minor, Gate B и имитация CI на macOS arm64](budget97.md#автономный-full) · [две пары на локальном шлюзе](block1/README.md#локальный-шлюз-codex-cli-01800) | вручную | эксперимент |
| Codex CLI | codex-cli 0.180.0 | prototype-first | minor/major · spike, A, B | терминал, чат после доверия к хуку | не проверен | вручную | эксперимент |
| Codex CLI | codex-cli 0.180.0 | contract-first | major · contract, A, B | терминал, чат после доверия к хуку | не проверен | вручную | эксперимент |
| Kimi Code | 2.11.0 | light | patch · B | терминал | не проверен | вручную | эксперимент |
| Kimi Code | 2.11.0 | spec | minor/major · A, B | терминал | не проверен | вручную | эксперимент |
| Kimi Code | 2.11.0 | prototype-first | minor/major · spike, A, B | терминал | не проверен | вручную | эксперимент |
| Kimi Code | 2.11.0 | contract-first | major · contract, A, B | терминал | не проверен | вручную | эксперимент |
| Antigravity | 1.6.4 | light | patch · B | терминал | не проверен | вручную | эксперимент |
| Antigravity | 1.6.4 | spec | minor/major · A, B | терминал | не проверен | вручную | эксперимент |
| Antigravity | 1.6.4 | prototype-first | minor/major · spike, A, B | терминал | не проверен | вручную | эксперимент |
| Antigravity | 1.6.4 | contract-first | major · contract, A, B | терминал | не проверен | вручную | эксперимент |

Для Codex CLI на macOS arm64 проверены четыре контрольные попытки с ответами стенда и семь сценариев отказа. Первый внешний CI, качество работы модели и стоимость доставки пока не измерены. [Условия живого пилота](pilot97.md#сверка-готовности-первого-блока).
