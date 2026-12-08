#!/usr/bin/env bash
# SubagentStop hook: validates JSON verdict reports produced by
# deliver-spec-reviewer and deliver-code-reviewer.
set -euo pipefail

input=$(cat)

stop_hook_active=$(jq -r '.stop_hook_active // false' <<<"$input" 2>/dev/null || echo false)
[ "$stop_hook_active" != "true" ] || exit 0

agent_type=$(jq -r '.agent_type // empty' <<<"$input" 2>/dev/null || true)
case "$agent_type" in
  *deliver-spec-reviewer|*deliver-code-reviewer)
    ;;
  *)
    exit 0
    ;;
esac

msg=$(jq -r '.last_assistant_message // empty' <<<"$input" 2>/dev/null || true)
report_path=$(printf '%s\n' "$msg" | grep -Eo '(/[^[:space:]"'\''`,)]+|[^[:space:]"'\''`,)]*)\.agents/deliver/reports/[^[:space:]"'\''`,)]+\.json' | head -n 1 || true)

if [ -z "$report_path" ]; then
  echo "Invalid reviewer output: return message must include the absolute report_path (*.json under .agents/deliver/reports/)." >&2
  exit 2
fi

if [ ! -f "$report_path" ]; then
  echo "Missing review report file: ${report_path}. Write the JSON report before finishing." >&2
  exit 2
fi

err=$(jq -r '
  def valid_sev: . == "BLOCKER" or . == "MAJOR" or . == "MINOR";
  def valid_owner: . == "implementer" or . == "tester" or . == "orchestrator";
  if type != "object" then "root must be a JSON object"
  elif (.verdict != "NO_OBJECTIONS" and .verdict != "OBJECTIONS") then "verdict must be NO_OBJECTIONS or OBJECTIONS"
  elif (.issues | type) != "array" then "issues must be an array"
  elif any(.issues[];
    (type != "object")
    or ((.id | type) != "string" or (.id | length) == 0)
    or ((.severity | valid_sev) | not)
    or ((.owner | valid_owner) | not)
    or ((.location | type) != "string")
    or ((.rule | type) != "string")
    or ((.summary | type) != "string" or (.summary | length) == 0)
    or ((.fix | type) != "string")
    or ((.source | type) != "string" or (.source | length) == 0)
  ) then "every issue must have id, severity (BLOCKER|MAJOR|MINOR), owner (implementer|tester|orchestrator), location, rule, summary, fix, source"
  elif (.verdict == "NO_OBJECTIONS" and any(.issues[]; .severity == "BLOCKER" or .severity == "MAJOR")) then "verdict NO_OBJECTIONS cannot contain BLOCKER or MAJOR issues"
  else "OK" end
' "$report_path" 2>&1) || {
  echo "Review report ${report_path} is not valid JSON: ${err}" >&2
  exit 2
}

if [ "$err" != "OK" ]; then
  echo "Review report ${report_path} failed schema validation: ${err}" >&2
  exit 2
fi

exit 0
