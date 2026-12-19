# Sourced by test-hooks-and-statusline.sh.
test_review_validation() {
  local dir="$TMPDIR_TEST/validation" rel="My Project/.agents/deliver/reports/check.json"
  local minimal='{"verdict":"NO_OBJECTIONS","issues":[]}'
  local field value message rc payload
  mkdir -p "$dir/My Project/.agents/deliver/reports" "$dir/Project/.agents/deliver/reports"
  printf '%s\n' "$minimal" > "$dir/$rel"
  bash "$ROOT/bin/validate-review-json.sh" "$dir/$rel"

  for field in reviewer diff_base mode created_at positive_notes merged_from sources confidence; do
    for value in null 42 false; do
      case "$field" in
        sources|confidence)
          jq --arg key "$field" --argjson value "$value" '
            .issues = [{id:"1",severity:"MINOR",owner:"tester",location:"test",rule:"rule",
                        summary:"note",fix:"fix",source:"reviewer",($key):$value}]' <<<"$minimal" ;;
        *)
          jq --arg key "$field" --argjson value "$value" '.[$key] = $value' <<<"$minimal" ;;
      esac > "$dir/bad.json"
      rc=0
      message=$(bash "$ROOT/bin/validate-review-json.sh" "$dir/bad.json" 2>&1) || rc=$?
      assert_eq "validator rejects $field=$value" 1 "$rc"
      assert_contains "validator identifies $field=$value" "$field" "$message"
    done
  done

  for message in "\`$dir/$rel\`"$'\nNO_OBJECTIONS' "$dir/$rel" "Report: \`$dir/$rel\` NO_OBJECTIONS" "file://$dir/$rel" "report_path=$rel" "$rel"; do
    payload=$(jq -n --arg cwd "$dir" --arg msg "$message" \
      '{agent_type:"deliver-code-reviewer",cwd:$cwd,last_assistant_message:$msg}')
    rc=0
    bash "$ROOT/hooks/validate-review-json.sh" <<<"$payload" 2>/dev/null || rc=$?
    assert_eq "hook handles spaces in $message" 0 "$rc"
  done

  payload=$(jq -n --arg msg "\`$dir/$rel missing.json\`" \
    '{agent_type:"deliver-code-reviewer",last_assistant_message:$msg}')
  rc=0
  bash "$ROOT/hooks/validate-review-json.sh" <<<"$payload" 2>/dev/null || rc=$?
  assert_eq "hook does not accept existing .json prefix of a missing filename" 2 "$rc"

  # A suffix of the missing path exists relative to cwd. Never validate it instead.
  printf '%s\n' "$minimal" > "$dir/Project/.agents/deliver/reports/check.json"
  payload=$(jq -n --arg cwd "$dir" --arg msg "$dir/Missing Project/.agents/deliver/reports/check.json" \
    '{agent_type:"deliver-code-reviewer",cwd:$cwd,last_assistant_message:$msg}')
  rc=0
  bash "$ROOT/hooks/validate-review-json.sh" <<<"$payload" 2>/dev/null || rc=$?
  assert_eq "hook rejects missing full path despite existing suffix" 2 "$rc"
}
test_review_validation
