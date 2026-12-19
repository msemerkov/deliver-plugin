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
  def invalid_string(key): has(key) and (.[key] | type) != "string";
  if type != "object" then "root must be a JSON object"
  else
    (.reviewer // "") as $rev |
    if (.verdict != "NO_OBJECTIONS" and .verdict != "OBJECTIONS") then "verdict must be NO_OBJECTIONS or OBJECTIONS"
    elif (.issues | type) != "array" then "issues must be an array"
    elif invalid_string("reviewer") then "reviewer must be a string"
    elif invalid_string("mode") then "mode must be a string"
    elif invalid_string("diff_base") then "diff_base must be a string"
    elif invalid_string("created_at") then "created_at must be a string"
    elif (has("positive_notes") and ((.positive_notes | type) != "array" or any(.positive_notes[]; type != "string"))) then "positive_notes must be an array of strings"
    elif (has("merged_from") and ((.merged_from | type) != "array" or any(.merged_from[]; type != "string"))) then "merged_from must be an array of strings"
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
    ) then "every issue must have id, severity (BLOCKER|MAJOR|MINOR), owner (implementer|tester|orchestrator), location, rule, summary, fix and source"
    elif any(.issues[]; has("sources") and ((.sources | type) != "array" or any(.sources[]; type != "string" or length == 0))) then "issue.sources must be an array of nonempty strings"
    elif any(.issues[]; has("confidence") and .confidence != "CONFIRMED" and .confidence != "PLAUSIBLE") then "issue.confidence must be CONFIRMED or PLAUSIBLE"
    elif any(.issues[]; (.source == "deliver-correctness-reviewer" or $rev == "deliver-correctness-reviewer") and (.confidence != "CONFIRMED" and .confidence != "PLAUSIBLE")) then "deliver-correctness-reviewer issues must include confidence (CONFIRMED or PLAUSIBLE)"
    elif any(.issues[]; .confidence == "PLAUSIBLE" and (.severity == "BLOCKER" or .severity == "MAJOR")) then "PLAUSIBLE issues must be capped at MINOR severity"
    elif (.verdict == "NO_OBJECTIONS" and any(.issues[]; .severity == "BLOCKER" or .severity == "MAJOR")) then "verdict NO_OBJECTIONS cannot contain BLOCKER or MAJOR issues"
    elif (.verdict == "OBJECTIONS" and (any(.issues[]; .severity == "BLOCKER" or .severity == "MAJOR") | not)) then "verdict OBJECTIONS requires at least one BLOCKER or MAJOR issue"
    else "OK" end
  end
' "$report_path" 2>&1) || {
  echo "Review report ${report_path} is not valid JSON: ${err}" >&2
  exit 1
}

if [ "$err" != "OK" ]; then
  echo "Review report ${report_path} failed schema validation: ${err}" >&2
  exit 1
fi

exit 0
