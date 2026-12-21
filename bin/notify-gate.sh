#!/usr/bin/env bash
# Portable gate notification helper for hosts without Claude Code's PushNotification tool.
# Usage: notify-gate.sh <event> <ticket> [detail]
# Events: gate-a | gate-b | cycle-limit | pipeline-failed
set -euo pipefail

event="${1:-}"
ticket="${2:-NO_TICKET}"
detail="${3:-}"

if [ -z "$event" ]; then
  echo "Usage: notify-gate.sh <gate-a|gate-b|cycle-limit|pipeline-failed|completed|engine-error|stalled|drift> <ticket> [detail]" >&2
  exit 1
fi

title="Deliver — ждёт тебя"

case "$event" in
  completed)
    title="Deliver"
    msg="deliver [${ticket}] — проверки CI завершены успешно"
    ;;
  engine-error)
    msg="deliver [${ticket}] — ошибка, проверь состояние задачи"
    ;;
  drift)
    msg="deliver [${ticket}] — статус на GitHub отличается, проверь reconcile --dry-run"
    ;;
  stalled)
    msg="deliver [${ticket}] — нет прогресса, проверь состояние задачи"
    ;;
  gate-a)
    msg="deliver [${ticket}]: Gate A — ждёт тебя (проверь спеку${detail:+: $detail})"
    ;;
  gate-b)
    msg="deliver [${ticket}]: Gate B — ждёт тебя (проверь diff и ревью${detail:+: $detail})"
    ;;
  cycle-limit)
    msg="deliver [${ticket}]: стоп после 3 циклов${detail:+ ($detail)} — ждёт тебя"
    ;;
  pipeline-failed)
    msg="deliver [${ticket}]: пайплайн требует внимания${detail:+ ($detail)} — ждёт тебя"
    ;;
  *)
    echo "Unknown event: ${event} (expected: gate-a, gate-b, cycle-limit, pipeline-failed)" >&2
    exit 1
    ;;
esac

# Keep notification text within mobile/desktop push limits (<= 180 chars).
if [ "${#msg}" -gt 180 ]; then
  msg="${msg:0:177}..."
fi

if [ "${DELIVER_NOTIFY_DRY_RUN:-0}" = "1" ]; then
  printf '%s: %s\n' "$title" "$msg"
  exit 0
fi

if command -v osascript >/dev/null 2>&1; then
  osascript \
    -e 'on run argv' \
    -e 'display notification (item 1 of argv) with title (item 2 of argv)' \
    -e 'end run' \
    -- "$msg" "$title" 2>/dev/null || true
elif command -v notify-send >/dev/null 2>&1; then
  notify-send "$title" "$msg" 2>/dev/null || true
fi

printf '%s\n' "$msg"
exit 0
