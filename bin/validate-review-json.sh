#!/usr/bin/env bash
# Portable validator for deliver reviewer JSON reports.
# Usage: validate-review-json.sh <report_path>
# Exit 0: valid. Exit 1: invalid (prints error to stderr).
set -euo pipefail

report_path="${1:-}"
if [ -z "$report_path" ]; then
  echo "Usage: validate-review-json.sh <report_path>" >&2
  exit 1
fi

if [ ! -f "$report_path" ]; then
  echo "Missing review report file: ${report_path}." >&2
  exit 1
fi

err=$(jq -r '
  def valid_sev: . == "BLOCKER" or . == "MAJOR" or . == "MINOR";
  def valid_owner: . == "implementer" or . == "tester" or . == "orchestrator";
  def valid_conf: . == null or . == "CONFIRMED" or . == "PLAUSIBLE";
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
    or ((.confidence | valid_conf) | not)
  ) then "every issue must have id, severity (BLOCKER|MAJOR|MINOR), owner (implementer|tester|orchestrator), location, rule, summary, fix, source, and valid optional confidence"
  elif any(.issues[]; .confidence == "PLAUSIBLE" and (.severity == "BLOCKER" or .severity == "MAJOR")) then "PLAUSIBLE issues must be capped at MINOR severity"
  elif (.verdict == "NO_OBJECTIONS" and any(.issues[]; .severity == "BLOCKER" or .severity == "MAJOR")) then "verdict NO_OBJECTIONS cannot contain BLOCKER or MAJOR issues"
  else "OK" end
' "$report_path" 2>&1) || {
  echo "Review report ${report_path} is not valid JSON: ${err}" >&2
  exit 1
}

if [ "$err" != "OK" ]; then
  echo "Review report ${report_path} failed schema validation: ${err}" >&2
  exit 1
fi

exit 0
