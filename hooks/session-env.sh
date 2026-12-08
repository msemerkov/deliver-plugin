#!/usr/bin/env bash
# SessionStart hook: persist Claude Code session_id into $CLAUDE_ENV_FILE
# so the deliver orchestrator can record $DELIVER_SESSION_ID in progress.json.
set -euo pipefail

input=$(cat)
[ -n "${CLAUDE_ENV_FILE:-}" ] || exit 0

session_id=$(jq -r '.session_id // empty' <<<"$input" 2>/dev/null || true)
[ -n "$session_id" ] || exit 0

# Only persist safe identifier characters.
if [[ "$session_id" =~ ^[A-Za-z0-9._-]+$ ]]; then
  printf 'export DELIVER_SESSION_ID=%q\n' "$session_id" >> "$CLAUDE_ENV_FILE"
fi
exit 0
