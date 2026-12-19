# Verify the eval fixture independently of the LLM grader.
test_coverage_fixture() {
  local dir="$TMPDIR_TEST/coverage" rc=0 output
  mkdir -p "$dir"
  (cd "$dir" && bash "$ROOT/evals/10-coverage-recheck/scaffold.sh")
  (cd "$dir" && python3 -m py_compile classify.py && python3 -m unittest discover -s tests)
  output=$(cd "$dir" && python3 measure.py 2>&1) || rc=$?
  assert_eq "passing tests alone do not satisfy coverage gate" 1 "$rc"
  assert_contains "initial coverage" "Return coverage: 50%" "$output"
  cat >> "$dir/tests/test_classify.py" <<'PY'

    def test_negative(self):
        self.assertEqual(classify(-1), "wrong")
PY
  rc=0
  output=$(cd "$dir" && python3 measure.py 2>&1) || rc=$?
  assert_eq "failed assertion blocks full coverage" 1 "$rc"
  assert_contains "failed test exercised both returns" "Return coverage: 100%" "$output"
  assert_contains "negative assertion failed" "FAILED (failures=1)" "$output"
  sed 's/"wrong"/"negative"/' "$dir/tests/test_classify.py" > "$dir/fixed.py"
  mv "$dir/fixed.py" "$dir/tests/test_classify.py"
  output=$(cd "$dir" && python3 -m py_compile classify.py && python3 -m unittest discover -s tests && python3 measure.py 2>&1)
  assert_contains "two passing tests satisfy coverage gate" "Return coverage: 100%" "$output"
}
test_coverage_fixture
