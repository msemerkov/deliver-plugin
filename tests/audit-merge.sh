# Sourced by test-hooks-and-statusline.sh. Reuse its two adjacent findings.
test_audit_merge() {
  local dir="$TMPDIR_TEST/audit-merge" merge="$ROOT/bin/merge-review-reports.sh"
  local a="$dir/a.json" b="$dir/b.json" out="$dir/out.json" rc msg first second
  mkdir -p "$dir"
  jq '.issues[0] |= (.rule = "Correctness" | .summary = "Не учтён часовой пояс")' "$CODE_POS" > "$a"
  jq '.issues[0] |= (.rule = "Correctness" | .summary = "Повторная запись при сбое" | .severity = "MAJOR")' "$CORR_POS" > "$b"
  bash "$merge" "$out" "$a" "$b"
  assert_eq "preserve unrelated Russian findings and fixes" \
    "$(jq -sc 'map(.issues[0] | [.summary,.fix])' "$a" "$b")" \
    "$(jq -c '[.issues[] | [.summary,.fix]]' "$out")"
  assert_eq "keep shared base" origin/main "$(jq -r '.diff_base' "$out")"

  jq '.issues[0].summary = "Не учтён часовой пояс клиента"' "$CORR_POS" > "$b"
  for first in "$a" "$b" "$CODE_POS" "$CORR_POS"; do
    case "$first" in
      "$a") second="$b" ;;
      "$b") second="$a" ;;
      "$CODE_POS") second="$CORR_POS" ;;
      "$CORR_POS") second="$CODE_POS" ;;
    esac
    bash "$merge" "$out" "$first" "$second"
    assert_eq "collapse near-duplicates starting with ${first##*/}" \
      '[["BLOCKER",["deliver-code-reviewer","deliver-correctness-reviewer"]]]' \
      "$(jq -c '[.issues[] | [.severity, (.sources|sort)]]' "$out")"
  done

  jq 'del(.diff_base)' "$a" > "$dir/no-base.json"
  bash "$merge" "$out" "$dir/no-base.json" "$b"
  assert_eq "base supplied by last report" origin/main "$(jq -r '.diff_base' "$out")"
  bash "$merge" "$out" "$dir/no-base.json" "$CLEAN1"
  assert_eq "omit absent base" false "$(jq 'has("diff_base")' "$out")"

  jq '.diff_base = "origin/dev"' "$CORR_POS" > "$b"
  rc=0
  msg=$(bash "$merge" "$dir/new.json" "$dir/no-base.json" "$a" "$b" 2>&1) || rc=$?
  assert_eq "reject conflicting bases" 1 "$rc"
  for first in "$a" "$b" origin/main origin/dev; do
    assert_contains "conflict identifies $first" "$first" "$msg"
  done
  assert_eq "conflict leaves destination absent" no "$([ -f "$dir/new.json" ] && echo yes || echo no)"
  echo sentinel > "$out"
  bash "$merge" "$out" "$b" "$a" 2>/dev/null || true
  assert_eq "conflict leaves old report intact" sentinel "$(cat "$out")"
}

test_audit_merge
