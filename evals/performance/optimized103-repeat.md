# Затраты CLI · №103

Время в миллисекундах. В основной таблице указаны медиана / p95 и изменение медианы. [Методика](README.md#сравнение-cli-103).

## Darwin · arm64 · Python 3.13.5 · git version 2.54.0 (Apple Git-157)

Пар на вариант — 20.

| Метрика | 2.7.0 | №103 | Изменение | Контроль 2.7.0 |
|---|---:|---:|---:|---:|
| Холодный next | 146.84 / 169.39 | 72.17 / 82.44 | -50.9% | 147.19 / 175.25 |
| До Gate B | 2763.52 / 3081.91 | 1461.41 / 1604.18 | -47.1% | 2808.10 / 3257.81 |
| Без тестовых команд | 2706.39 / 3018.42 | 1405.56 / 1545.21 | -48.1% | 2750.83 / 3190.92 |
| Время Git | 2270.78 / 2529.44 | 1069.74 / 1196.94 | -52.9% | 2305.96 / 2691.69 |
| Прямые дочерние процессы | 189.00 / 189.00 | 88.00 / 88.00 | -53.4% | 189.00 / 189.00 |
| Вызовы Git | 186.00 / 186.00 | 86.00 / 86.00 | -53.8% | 186.00 / 186.00 |
| Разбор состояния в mode | 2.00 / 2.00 | 1.00 / 1.00 | -50.0% | 2.00 / 2.00 |

Медианы по промежуточным версиям

| Версия | next | mode | Git до Gate B | Импорт CLI × 5 | До Gate B без тестов |
|---|---:|---:|---:|---:|---:|
| Итоговый вариант | 72.17 | 88.14 | 86 | 53.19 | 1405.56 |

Проверка p95 по командам №101

| Сценарий и команда | 2.7.0 | №103 | Изменение | Контроль 2.7.0 |
|---|---:|---:|---:|---:|
| `advice_cannot_change_active_route/init/ok` | 368.18 | 262.05 | -28.8% | 369.04 |
| `advice_cannot_change_active_route/recommend-route/ok` | 81.70 | 66.00 | -19.2% | 85.34 |
| `advice_cannot_change_active_route/status/ok` | 180.26 | 93.78 | -48.0% | 187.84 |
| `invalid_state/init/ok` | 340.35 | 262.97 | -22.7% | 361.17 |
| `invalid_state/next/invalid_journal` | 125.78 | 94.15 | -25.1% | 133.62 |
| `invalid_state/next/state_checksum_mismatch` | 123.08 | 87.83 | -28.6% | 123.81 |
| `invalid_state/next/unsupported_state_use_migrate_for_v1` | 122.54 | 94.12 | -23.2% | 131.63 |
| `invalid_state/status/invalid_journal` | 123.04 | 95.50 | -22.4% | 132.72 |
| `invalid_state/status/state_checksum_mismatch` | 141.79 | 94.28 | -33.5% | 135.87 |
| `invalid_state/status/unsupported_state_use_migrate_for_v1` | 123.80 | 89.56 | -27.7% | 136.45 |
| `preflight_without_state_is_read_only/preflight/[Errno 2] No such file or directory: '.agents/deliver/state.json'` | 124.47 | 92.66 | -25.6% | 145.61 |
| `replay/event/conflicting_event_id` | 554.08 | 390.97 | -29.4% | 502.43 |
| `replay/event/duplicate` | 218.95 | 133.08 | -39.2% | 234.08 |
| `replay/event/ok` | 408.73 | 220.77 | -46.0% | 388.68 |
| `replay/event/stale_revision` | 307.01 | 181.28 | -41.0% | 337.71 |
| `replay/init/ok` | 330.58 | 262.21 | -20.7% | 346.55 |
| `replay/next/ok` | 180.49 | 82.86 | -54.1% | 185.90 |
| `replay/status/ok` | 175.47 | 88.97 | -49.3% | 188.34 |
| `snapshot_and_next/git-check/ok` | 409.61 | 183.87 | -55.1% | 385.20 |
| `snapshot_and_next/init/ok` | 364.08 | 256.15 | -29.6% | 357.50 |
| `snapshot_and_next/next/ok` | 183.30 | 78.78 | -57.0% | 179.83 |
| `snapshot_and_next/status/ok` | 174.34 | 83.94 | -51.9% | 177.72 |
| `stale_approval/preflight/ok` | 326.38 | 171.89 | -47.3% | 358.01 |
| `stale_approval/preflight/stale_snapshot` | 354.70 | 180.40 | -49.1% | 359.34 |

Сценарии с ростом p95 более чем на 5% по сравнению с 2.7.0

- Проверяемая версия — 0 из 24. Максимальное изменение -19.2%.
- Повтор 2.7.0 — 10 из 24. Максимальное изменение +17.0%.

## Linux · aarch64 · Python 3.11.2 · git version 2.39.5

Пар на вариант — 20.

| Метрика | 2.7.0 | №103 | Изменение | Контроль 2.7.0 |
|---|---:|---:|---:|---:|
| Холодный next | 47.80 / 70.52 | 28.42 / 33.61 | -40.5% | 49.03 / 55.29 |
| До Gate B | 415.88 / 471.76 | 316.71 / 363.88 | -23.8% | 445.62 / 525.85 |
| Без тестовых команд | 386.70 / 439.75 | 287.93 / 323.28 | -25.5% | 411.81 / 490.45 |
| Время Git | 73.55 / 92.05 | 43.25 / 50.82 | -41.2% | 76.79 / 102.12 |
| Прямые дочерние процессы | 189.00 / 189.00 | 88.00 / 88.00 | -53.4% | 189.00 / 189.00 |
| Вызовы Git | 186.00 / 186.00 | 86.00 / 86.00 | -53.8% | 186.00 / 186.00 |
| Разбор состояния в mode | 2.00 / 2.00 | 1.00 / 1.00 | -50.0% | 2.00 / 2.00 |

Медианы по промежуточным версиям

| Версия | next | mode | Git до Gate B | Импорт CLI × 5 | До Gate B без тестов |
|---|---:|---:|---:|---:|---:|
| Итоговый вариант | 28.42 | 41.19 | 86 | 42.20 | 287.93 |

Проверка p95 по командам №101

| Сценарий и команда | 2.7.0 | №103 | Изменение | Контроль 2.7.0 |
|---|---:|---:|---:|---:|
| `advice_cannot_change_active_route/init/ok` | 73.05 | 66.76 | -8.6% | 75.22 |
| `advice_cannot_change_active_route/recommend-route/ok` | 49.97 | 40.47 | -19.0% | 53.63 |
| `advice_cannot_change_active_route/status/ok` | 52.74 | 39.77 | -24.6% | 53.36 |
| `invalid_state/init/ok` | 71.12 | 74.53 | +4.8% | 73.61 |
| `invalid_state/next/invalid_journal` | 51.44 | 40.78 | -20.7% | 52.94 |
| `invalid_state/next/state_checksum_mismatch` | 52.10 | 42.59 | -18.3% | 62.23 |
| `invalid_state/next/unsupported_state_use_migrate_for_v1` | 50.69 | 37.84 | -25.4% | 52.28 |
| `invalid_state/status/invalid_journal` | 49.56 | 45.24 | -8.7% | 56.45 |
| `invalid_state/status/state_checksum_mismatch` | 49.51 | 46.65 | -5.8% | 53.75 |
| `invalid_state/status/unsupported_state_use_migrate_for_v1` | 50.31 | 41.39 | -17.7% | 53.83 |
| `preflight_without_state_is_read_only/preflight/[Errno 2] No such file or directory: '.agents/deliver/state.json'` | 53.45 | 38.02 | -28.9% | 49.28 |
| `replay/event/conflicting_event_id` | 61.98 | 48.82 | -21.2% | 66.93 |
| `replay/event/duplicate` | 63.76 | 45.24 | -29.0% | 61.58 |
| `replay/event/ok` | 78.61 | 59.38 | -24.5% | 74.88 |
| `replay/event/stale_revision` | 59.20 | 46.45 | -21.5% | 61.69 |
| `replay/init/ok` | 71.93 | 71.05 | -1.2% | 75.64 |
| `replay/next/ok` | 59.92 | 35.19 | -41.3% | 61.09 |
| `replay/status/ok` | 53.02 | 40.43 | -23.7% | 54.62 |
| `snapshot_and_next/git-check/ok` | 63.92 | 40.84 | -36.1% | 62.44 |
| `snapshot_and_next/init/ok` | 76.14 | 73.77 | -3.1% | 83.18 |
| `snapshot_and_next/next/ok` | 53.72 | 39.89 | -25.7% | 58.38 |
| `snapshot_and_next/status/ok` | 54.87 | 35.51 | -35.3% | 58.26 |
| `stale_approval/preflight/ok` | 60.16 | 47.38 | -21.3% | 60.63 |
| `stale_approval/preflight/stale_snapshot` | 56.26 | 45.23 | -19.6% | 58.96 |

Сценарии с ростом p95 более чем на 5% по сравнению с 2.7.0

- Проверяемая версия — 0 из 24. Максимальное изменение +4.8%.
- Повтор 2.7.0 — 10 из 24. Максимальное изменение +19.5%.
