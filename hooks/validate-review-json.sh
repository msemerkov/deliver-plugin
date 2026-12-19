#!/usr/bin/env bash
# Claude Code SubagentStop adapter for reviewer JSON validation.
# Delegates core logic to bin/validate-review-json.sh.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
input=$(cat)

stop_hook_active=$(jq -r '.stop_hook_active // false' <<<"$input" 2>/dev/null || echo false)
[ "$stop_hook_active" != "true" ] || exit 0

agent_type=$(jq -r '.agent_type // empty' <<<"$input" 2>/dev/null || true)
case "$agent_type" in
  *deliver-spec-reviewer|*deliver-code-reviewer|*deliver-correctness-reviewer)
    ;;
  *)
    exit 0
    ;;
esac

cwd=$(jq -r '.cwd // empty' <<<"$input" 2>/dev/null || true)
# Anchor at a line or an explicit label so spaces cannot drop a path prefix.
report_path=$(jq -r '
  (.last_assistant_message // "")
  | split("\n")
  | map(sub("^[ \\t]*(?:[-*] )?"; "")
        | sub("^report(_path)?[ \\t]*[:=][ \\t]*"; ""; "i")
        | sub("^[`*\"<(\\x27]*(?:file://)?"; "")
        | match("^((?:[^\r\n`\"]*?/)?\\.agents/deliver/reports/[^\r\n`\"]+\\.json)(?=$|[\\s`*\"\\x27,.)>])")
        | .captures[0].string)
  | .[0] // empty
' <<<"$input" 2>/dev/null || true)

if [ -n "$report_path" ] && [[ "$report_path" != /* ]] && [ -n "$cwd" ]; then
  report_path="${cwd%/}/${report_path}"
fi

if [ -z "$report_path" ]; then
  echo "Invalid reviewer output: return message must include the absolute report_path (*.json under .agents/deliver/reports/)." >&2
  exit 2
fi

if ! bash "$SCRIPT_DIR/../bin/validate-review-json.sh" "$report_path"; then
  exit 2
fi
exit 0
