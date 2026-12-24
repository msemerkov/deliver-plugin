# Затраты CLI · №103

Время в миллисекундах. В основной таблице указаны медиана / p95 и изменение медианы. [Методика](README.md#сравнение-cli-103).

## Darwin · arm64 · Python 3.13.5 · git version 2.54.0 (Apple Git-157)

Пар на вариант — 20.

| Метрика | 2.7.0 | №103 | Изменение | Контроль 2.7.0 |
|---|---:|---:|---:|---:|
| Холодный next | 145.25 / 170.76 | 78.79 / 89.84 | -45.8% | 152.63 / 171.43 |
| До Gate B | 2747.73 / 3116.47 | 1554.92 / 1821.52 | -43.4% | 2799.38 / 3171.42 |
| Без тестовых команд | 2691.77 / 3053.89 | 1495.51 / 1748.53 | -44.4% | 2741.57 / 3081.47 |
| Время Git | 2231.49 / 2592.59 | 1092.16 / 1303.26 | -51.1% | 2272.61 / 2622.61 |
| Прямые дочерние процессы | 189.00 / 189.00 | 89.00 / 89.00 | -52.9% | 189.00 / 189.00 |
| Вызовы Git | 186.00 / 186.00 | 86.00 / 86.00 | -53.8% | 186.00 / 186.00 |
| Разбор состояния в mode | 2.00 / 2.00 | 1.00 / 1.00 | -50.0% | 2.00 / 2.00 |

Медианы по промежуточным версиям

| Версия | next | mode | Git до Gate B | Импорт CLI × 5 | До Gate B без тестов |
|---|---:|---:|---:|---:|---:|
| Итоговый вариант | 78.79 | 96.81 | 86 | 71.14 | 1495.51 |

Проверка p95 по командам №101

| Сценарий и команда | 2.7.0 | №103 | Изменение | Контроль 2.7.0 |
|---|---:|---:|---:|---:|
| `advice_cannot_change_active_route/init/ok` | 341.66 | 266.00 | -22.1% | 364.26 |
| `advice_cannot_change_active_route/recommend-route/ok` | 84.45 | 70.05 | -17.1% | 82.87 |
| `advice_cannot_change_active_route/status/ok` | 173.92 | 99.21 | -43.0% | 179.17 |
| `invalid_state/init/ok` | 376.03 | 270.56 | -28.0% | 376.75 |
| `invalid_state/next/invalid_journal` | 127.55 | 102.12 | -19.9% | 141.89 |
| `invalid_state/next/state_checksum_mismatch` | 131.30 | 94.91 | -27.7% | 134.39 |
| `invalid_state/next/unsupported_state_use_migrate_for_v1` | 128.02 | 98.31 | -23.2% | 131.25 |
| `invalid_state/status/invalid_journal` | 129.37 | 108.09 | -16.4% | 164.51 |
| `invalid_state/status/state_checksum_mismatch` | 154.90 | 104.81 | -32.3% | 133.95 |
| `invalid_state/status/unsupported_state_use_migrate_for_v1` | 125.31 | 111.15 | -11.3% | 124.91 |
| `preflight_without_state_is_read_only/preflight/[Errno 2] No such file or directory: '.agents/deliver/state.json'` | 125.33 | 96.93 | -22.7% | 132.17 |
| `replay/event/conflicting_event_id` | 539.62 | 370.28 | -31.4% | 512.00 |
| `replay/event/duplicate` | 257.52 | 152.81 | -40.7% | 241.29 |
| `replay/event/ok` | 373.63 | 244.23 | -34.6% | 399.49 |
| `replay/event/stale_revision` | 386.43 | 169.87 | -56.0% | 326.79 |
| `replay/init/ok` | 350.67 | 277.09 | -21.0% | 324.68 |
| `replay/next/ok` | 193.81 | 97.70 | -49.6% | 182.51 |
| `replay/status/ok` | 203.99 | 107.34 | -47.4% | 183.36 |
| `snapshot_and_next/git-check/ok` | 397.19 | 212.12 | -46.6% | 373.57 |
| `snapshot_and_next/init/ok` | 447.70 | 273.42 | -38.9% | 350.94 |
| `snapshot_and_next/next/ok` | 181.36 | 91.86 | -49.3% | 179.24 |
| `snapshot_and_next/status/ok` | 173.48 | 100.44 | -42.1% | 171.02 |
| `stale_approval/preflight/ok` | 348.31 | 183.25 | -47.4% | 352.57 |
| `stale_approval/preflight/stale_snapshot` | 345.39 | 175.20 | -49.3% | 335.34 |

Сценарии с ростом p95 более чем на 5% по сравнению с 2.7.0

- Проверяемая версия — 0 из 24. Максимальное изменение -11.3%.
- Повтор 2.7.0 — 5 из 24. Максимальное изменение +27.2%.

## Linux · aarch64 · Python 3.11.2 · git version 2.39.5

Пар на вариант — 20.

| Метрика | 2.7.0 | №103 | Изменение | Контроль 2.7.0 |
|---|---:|---:|---:|---:|
| Холодный next | 48.36 / 55.94 | 30.81 / 36.12 | -36.3% | 47.88 / 58.91 |
| До Gate B | 438.82 / 501.16 | 371.78 / 415.46 | -15.3% | 420.56 / 505.53 |
| Без тестовых команд | 409.59 / 467.91 | 342.00 / 368.19 | -16.5% | 391.69 / 473.98 |
| Время Git | 78.69 / 90.98 | 37.88 / 49.18 | -51.9% | 75.05 / 94.04 |
| Прямые дочерние процессы | 189.00 / 189.00 | 89.00 / 89.00 | -52.9% | 189.00 / 189.00 |
| Вызовы Git | 186.00 / 186.00 | 86.00 / 86.00 | -53.8% | 186.00 / 186.00 |
| Разбор состояния в mode | 2.00 / 2.00 | 1.00 / 1.00 | -50.0% | 2.00 / 2.00 |

Медианы по промежуточным версиям

| Версия | next | mode | Git до Gate B | Импорт CLI × 5 | До Gate B без тестов |
|---|---:|---:|---:|---:|---:|
| Итоговый вариант | 30.81 | 42.72 | 86 | 52.05 | 342.00 |

Проверка p95 по командам №101

| Сценарий и команда | 2.7.0 | №103 | Изменение | Контроль 2.7.0 |
|---|---:|---:|---:|---:|
| `advice_cannot_change_active_route/init/ok` | 75.73 | 74.87 | -1.1% | 69.61 |
| `advice_cannot_change_active_route/recommend-route/ok` | 61.12 | 42.93 | -29.8% | 51.61 |
| `advice_cannot_change_active_route/status/ok` | 80.15 | 48.57 | -39.4% | 52.67 |
| `invalid_state/init/ok` | 74.80 | 73.32 | -2.0% | 71.42 |
| `invalid_state/next/invalid_journal` | 54.23 | 40.51 | -25.3% | 49.32 |
| `invalid_state/next/state_checksum_mismatch` | 54.35 | 40.47 | -25.5% | 52.44 |
| `invalid_state/next/unsupported_state_use_migrate_for_v1` | 54.22 | 43.07 | -20.6% | 52.93 |
| `invalid_state/status/invalid_journal` | 61.53 | 43.79 | -28.8% | 50.36 |
| `invalid_state/status/state_checksum_mismatch` | 58.09 | 48.13 | -17.1% | 48.72 |
| `invalid_state/status/unsupported_state_use_migrate_for_v1` | 52.98 | 45.09 | -14.9% | 50.41 |
| `preflight_without_state_is_read_only/preflight/[Errno 2] No such file or directory: '.agents/deliver/state.json'` | 52.22 | 39.79 | -23.8% | 52.50 |
| `replay/event/conflicting_event_id` | 60.70 | 53.14 | -12.5% | 60.61 |
| `replay/event/duplicate` | 61.40 | 57.95 | -5.6% | 63.01 |
| `replay/event/ok` | 74.01 | 61.50 | -16.9% | 78.60 |
| `replay/event/stale_revision` | 55.53 | 47.38 | -14.7% | 60.41 |
| `replay/init/ok` | 70.69 | 69.90 | -1.1% | 82.83 |
| `replay/next/ok` | 53.09 | 37.17 | -30.0% | 57.73 |
| `replay/status/ok` | 53.07 | 45.93 | -13.5% | 58.12 |
| `snapshot_and_next/git-check/ok` | 62.07 | 44.17 | -28.8% | 62.03 |
| `snapshot_and_next/init/ok` | 69.11 | 72.77 | +5.3% | 79.09 |
| `snapshot_and_next/next/ok` | 55.06 | 38.08 | -30.8% | 54.37 |
| `snapshot_and_next/status/ok` | 51.55 | 49.47 | -4.0% | 53.77 |
| `stale_approval/preflight/ok` | 57.77 | 47.33 | -18.1% | 56.59 |
| `stale_approval/preflight/stale_snapshot` | 58.18 | 43.60 | -25.1% | 56.91 |

Сценарии с ростом p95 более чем на 5% по сравнению с 2.7.0

- Проверяемая версия — 1 из 24. Максимальное изменение +5.3%.
- Повтор 2.7.0 — 6 из 24. Максимальное изменение +17.2%.
