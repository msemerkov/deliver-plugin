# Затраты CLI · №103

Время в миллисекундах. В основной таблице указаны медиана / p95 и изменение медианы. [Методика](README.md#сравнение-cli-103).

## Darwin · arm64 · Python 3.13.5 · git version 2.54.0 (Apple Git-157)

Пар на вариант — 20.

| Метрика | 2.7.0 | №103 | Изменение | Контроль 2.7.0 |
|---|---:|---:|---:|---:|
| Холодный next | 145.72 / 161.72 | 68.93 / 76.80 | -52.7% | 147.82 / 159.20 |
| До Gate B | 2694.15 / 3028.98 | 1384.34 / 1481.78 | -48.6% | 2693.35 / 2952.03 |
| Без тестовых команд | 2638.59 / 2965.95 | 1328.67 / 1419.89 | -49.6% | 2638.11 / 2897.13 |
| Время Git | 2202.19 / 2467.31 | 1034.13 / 1093.83 | -53.0% | 2205.88 / 2460.80 |
| Прямые дочерние процессы | 189.00 / 189.00 | 88.00 / 88.00 | -53.4% | 189.00 / 189.00 |
| Вызовы Git | 186.00 / 186.00 | 86.00 / 86.00 | -53.8% | 186.00 / 186.00 |
| Разбор состояния в mode | 2.00 / 2.00 | 1.00 / 1.00 | -50.0% | 2.00 / 2.00 |

Медианы по промежуточным версиям

| Версия | next | mode | Git до Gate B | Импорт CLI × 5 | До Gate B без тестов |
|---|---:|---:|---:|---:|---:|
| Итоговый вариант | 68.93 | 63.35 | 86 | 48.03 | 1328.67 |

Проверка p95 по командам №101

| Сценарий и команда | 2.7.0 | №103 | Изменение | Контроль 2.7.0 |
|---|---:|---:|---:|---:|
| `advice_cannot_change_active_route/init/ok` | 323.15 | 236.53 | -26.8% | 334.84 |
| `advice_cannot_change_active_route/recommend-route/ok` | 76.31 | 57.35 | -24.8% | 77.48 |
| `advice_cannot_change_active_route/status/ok` | 160.82 | 79.56 | -50.5% | 162.41 |
| `invalid_state/init/ok` | 356.85 | 236.85 | -33.6% | 337.82 |
| `invalid_state/next/invalid_journal` | 140.79 | 80.42 | -42.9% | 120.93 |
| `invalid_state/next/state_checksum_mismatch` | 145.47 | 78.08 | -46.3% | 123.10 |
| `invalid_state/next/unsupported_state_use_migrate_for_v1` | 124.20 | 79.93 | -35.6% | 118.76 |
| `invalid_state/status/invalid_journal` | 125.07 | 83.66 | -33.1% | 121.72 |
| `invalid_state/status/state_checksum_mismatch` | 123.33 | 90.92 | -26.3% | 120.61 |
| `invalid_state/status/unsupported_state_use_migrate_for_v1` | 128.71 | 83.12 | -35.4% | 119.96 |
| `preflight_without_state_is_read_only/preflight/[Errno 2] No such file or directory: '.agents/deliver/state.json'` | 122.78 | 81.01 | -34.0% | 124.27 |
| `replay/event/conflicting_event_id` | 476.78 | 307.15 | -35.6% | 457.79 |
| `replay/event/duplicate` | 219.23 | 110.07 | -49.8% | 215.94 |
| `replay/event/ok` | 373.60 | 211.78 | -43.3% | 365.19 |
| `replay/event/stale_revision` | 291.25 | 139.31 | -52.2% | 288.60 |
| `replay/init/ok` | 322.88 | 238.70 | -26.1% | 338.47 |
| `replay/next/ok` | 162.11 | 74.13 | -54.3% | 172.38 |
| `replay/status/ok` | 165.57 | 78.22 | -52.8% | 166.38 |
| `snapshot_and_next/git-check/ok` | 351.30 | 184.89 | -47.4% | 356.85 |
| `snapshot_and_next/init/ok` | 336.80 | 235.60 | -30.0% | 337.50 |
| `snapshot_and_next/next/ok` | 163.12 | 78.05 | -52.2% | 175.80 |
| `snapshot_and_next/status/ok` | 168.29 | 78.85 | -53.1% | 166.77 |
| `stale_approval/preflight/ok` | 313.31 | 168.84 | -46.1% | 324.18 |
| `stale_approval/preflight/stale_snapshot` | 315.76 | 164.10 | -48.0% | 312.10 |

Сценарии с ростом p95 более чем на 5% по сравнению с 2.7.0

- Проверяемая версия — 0 из 24. Максимальное изменение -24.8%.
- Повтор 2.7.0 — 2 из 24. Максимальное изменение +7.8%.

## Linux · aarch64 · Python 3.11.2 · git version 2.39.5

Пар на вариант — 20.

| Метрика | 2.7.0 | №103 | Изменение | Контроль 2.7.0 |
|---|---:|---:|---:|---:|
| Холодный next | 45.55 / 51.33 | 23.24 / 26.95 | -49.0% | 48.33 / 50.40 |
| До Gate B | 414.94 / 440.96 | 284.36 / 303.96 | -31.5% | 416.79 / 448.88 |
| Без тестовых команд | 384.39 / 409.44 | 256.33 / 273.80 | -33.3% | 388.31 / 418.43 |
| Время Git | 70.57 / 79.41 | 36.66 / 41.72 | -48.0% | 71.24 / 79.24 |
| Прямые дочерние процессы | 189.00 / 189.00 | 88.00 / 88.00 | -53.4% | 189.00 / 189.00 |
| Вызовы Git | 186.00 / 186.00 | 86.00 / 86.00 | -53.8% | 186.00 / 186.00 |
| Разбор состояния в mode | 2.00 / 2.00 | 1.00 / 1.00 | -50.0% | 2.00 / 2.00 |

Медианы по промежуточным версиям

| Версия | next | mode | Git до Gate B | Импорт CLI × 5 | До Gate B без тестов |
|---|---:|---:|---:|---:|---:|
| Итоговый вариант | 23.24 | 23.41 | 86 | 35.32 | 256.33 |

Проверка p95 по командам №101

| Сценарий и команда | 2.7.0 | №103 | Изменение | Контроль 2.7.0 |
|---|---:|---:|---:|---:|
| `advice_cannot_change_active_route/init/ok` | 68.02 | 55.76 | -18.0% | 70.10 |
| `advice_cannot_change_active_route/recommend-route/ok` | 49.30 | 33.16 | -32.7% | 49.12 |
| `advice_cannot_change_active_route/status/ok` | 50.53 | 29.73 | -41.2% | 52.58 |
| `invalid_state/init/ok` | 67.75 | 58.41 | -13.8% | 66.31 |
| `invalid_state/next/invalid_journal` | 51.40 | 34.07 | -33.7% | 47.34 |
| `invalid_state/next/state_checksum_mismatch` | 47.31 | 31.93 | -32.5% | 50.89 |
| `invalid_state/next/unsupported_state_use_migrate_for_v1` | 49.48 | 31.34 | -36.7% | 45.33 |
| `invalid_state/status/invalid_journal` | 48.49 | 33.98 | -29.9% | 46.39 |
| `invalid_state/status/state_checksum_mismatch` | 46.65 | 34.61 | -25.8% | 46.92 |
| `invalid_state/status/unsupported_state_use_migrate_for_v1` | 47.85 | 34.79 | -27.3% | 47.56 |
| `preflight_without_state_is_read_only/preflight/[Errno 2] No such file or directory: '.agents/deliver/state.json'` | 49.03 | 31.40 | -36.0% | 48.48 |
| `replay/event/conflicting_event_id` | 60.96 | 42.32 | -30.6% | 57.73 |
| `replay/event/duplicate` | 59.84 | 40.15 | -32.9% | 60.45 |
| `replay/event/ok` | 68.67 | 45.51 | -33.7% | 69.50 |
| `replay/event/stale_revision` | 54.12 | 36.90 | -31.8% | 56.41 |
| `replay/init/ok` | 70.83 | 57.11 | -19.4% | 68.51 |
| `replay/next/ok` | 49.27 | 26.40 | -46.4% | 51.32 |
| `replay/status/ok` | 50.28 | 28.68 | -43.0% | 50.94 |
| `snapshot_and_next/git-check/ok` | 55.95 | 31.46 | -43.8% | 55.38 |
| `snapshot_and_next/init/ok` | 69.39 | 55.95 | -19.4% | 70.34 |
| `snapshot_and_next/next/ok` | 51.35 | 27.80 | -45.9% | 49.47 |
| `snapshot_and_next/status/ok` | 50.41 | 29.02 | -42.4% | 49.98 |
| `stale_approval/preflight/ok` | 56.98 | 40.70 | -28.6% | 54.34 |
| `stale_approval/preflight/stale_snapshot` | 55.58 | 33.59 | -39.6% | 56.30 |

Сценарии с ростом p95 более чем на 5% по сравнению с 2.7.0

- Проверяемая версия — 0 из 24. Максимальное изменение -13.8%.
- Повтор 2.7.0 — 1 из 24. Максимальное изменение +7.6%.
