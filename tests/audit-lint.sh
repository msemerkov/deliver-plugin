# Task 22. Check the specific issue because the fixture also has EARS notes.
check_bulk_safeguard() {
  local section="$1" statement="$2" expected="$3" mode report rc
  local spec="$TMPDIR_TEST/bulk-safeguard.md"
  awk -v heading="## $section" -v statement="$statement" \
    '{print} $0 == heading {print "- " statement}' \
    "$ROOT/evals/fixtures/specs/defect-bulk-delete.md" > "$spec"
  for mode in lightweight repo-workflow; do
    rc=0
    report=$(bash "$ROOT/bin/lint-spec.sh" "$spec" --mode "$mode") || rc=$?
    assert_eq "$mode $statement exit" "$expected" "$rc"
    assert_eq "$mode $statement bulk issue" "$expected" \
      "$(jq '[.issues[] | select(.rule == "Destructive / bulk operations" and .severity == "MAJOR")] | length' <<<"$report")"
  done
}

check_bulk_safeguard Non-goals "Add a kill switch." 1
check_bulk_safeguard Non-goals "Batching is explicitly out of scope." 1
check_bulk_safeguard Behaviour "Run without batching or a kill switch." 1
check_bulk_safeguard Behaviour "Batching is not supported." 1
check_bulk_safeguard Behaviour "Delete in batches of 1000 rows and stop when the feature flag is off." 0
check_bulk_safeguard Behaviour "No throttling. Delete in batches of 1000 rows." 0
