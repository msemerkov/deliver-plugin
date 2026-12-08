#!/usr/bin/env bash
# Claude Code PreToolUse adapter for Edit|Write|NotebookEdit.
# Delegates core logic to bin/check-main-checkout.sh.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
input=$(cat)

session_id=$(jq -r '.session_id // empty' <<<"$input" 2>/dev/null || true)
cwd=$(jq -r '.cwd // empty' <<<"$input" 2>/dev/null || true)
file_path=$(jq -r '.tool_input.file_path // .tool_input.notebook_path // empty' <<<"$input" 2>/dev/null || true)

[ -n "$session_id" ] && [ -n "$file_path" ] || exit 0

rc=0
reason=$(bash "$SCRIPT_DIR/../bin/check-main-checkout.sh" "$file_path" "$session_id" "${cwd:-$PWD}") || rc=$?

if [ "$rc" -eq 2 ]; then
  jq -n --arg reason "$reason" '{
    hookSpecificOutput: {
      hookEventName: "PreToolUse",
      permissionDecision: "deny",
      permissionDecisionReason: $reason
    }
  }'
fi
exit 0
