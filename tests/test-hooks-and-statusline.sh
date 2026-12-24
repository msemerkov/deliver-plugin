#!/usr/bin/env bash
# Deterministic unit tests for lib/active-flow.sh, scripts/statusline.sh, and hooks/*.sh.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMPDIR_TEST="$(mktemp -d)"
trap 'rm -rf "$TMPDIR_TEST"' EXIT

PASS=0
FAIL=0

assert_eq() {
  local name="$1" expected="$2" actual="$3"
  if [ "$expected" = "$actual" ]; then
    echo "PASS: $name"
    PASS=$((PASS + 1))
  else
    echo "FAIL: $name (expected='$expected', actual='$actual')" >&2
    FAIL=$((FAIL + 1))
  fi
}

assert_contains() {
  local name="$1" needle="$2" haystack="$3"
  if [[ "$haystack" == *"$needle"* ]]; then
    echo "PASS: $name"
    PASS=$((PASS + 1))
  else
    echo "FAIL: $name (expected to contain '$needle', got '$haystack')" >&2
    FAIL=$((FAIL + 1))
  fi
}

# Set up a fixture git repo with one worktree.
REPO="$TMPDIR_TEST/repo"
mkdir -p "$REPO"
git -C "$REPO" init -q -b main
git -C "$REPO" config user.email "test@example.com"
git -C "$REPO" config user.name "Test"
echo "hello" > "$REPO/README.md"
git -C "$REPO" add README.md
git -C "$REPO" commit -q -m "init"

WT="$REPO/.claude/worktrees/feature+demo"
git -C "$REPO" worktree add -q "$WT" -b feature/demo
mkdir -p "$WT/.agents/deliver/reports"

PROGRESS="$WT/.agents/deliver/progress.json"
cat > "$PROGRESS" <<'EOF'
{
  "flow": "deliver DEMO-1 — test",
  "session_id": "sess-active-1",
  "steps": ["intake", "worktree", "classify", "implement"],
  "current": 4,
  "note": "coding"
}
EOF

# 1. session-env.sh
ENV_FILE="$TMPDIR_TEST/claude.env"
CLAUDE_ENV_FILE="$ENV_FILE" bash "$ROOT/hooks/session-env.sh" <<< '{"session_id":"sess-abc_123"}'
assert_contains "session-env exports DELIVER_SESSION_ID" "export DELIVER_SESSION_ID=sess-abc_123" "$(cat "$ENV_FILE")"

# 2. guard-main-checkout.sh — denies write to main checkout for matching session
out=$(bash "$ROOT/hooks/guard-main-checkout.sh" <<< "{\"session_id\":\"sess-active-1\",\"cwd\":\"$REPO\",\"tool_name\":\"Write\",\"tool_input\":{\"file_path\":\"$REPO/README.md\"}}")
assert_eq "guard denies main checkout existing file" "deny" "$(jq -r '.hookSpecificOutput.permissionDecision // empty' <<<"$out")"
assert_contains "guard deny names worktree path" "feature+demo" "$(jq -r '.hookSpecificOutput.permissionDecisionReason // empty' <<<"$out")"

# 3. guard-main-checkout.sh — denies new file in non-existent subdir of main checkout
out=$(bash "$ROOT/hooks/guard-main-checkout.sh" <<< "{\"session_id\":\"sess-active-1\",\"cwd\":\"$REPO\",\"tool_name\":\"Write\",\"tool_input\":{\"file_path\":\"$REPO/newdir/nested/file.py\"}}")
assert_eq "guard denies new file in non-existent subdir" "deny" "$(jq -r '.hookSpecificOutput.permissionDecision // empty' <<<"$out")"

# 4. guard-main-checkout.sh — allows write inside worktree for matching session
out=$(bash "$ROOT/hooks/guard-main-checkout.sh" <<< "{\"session_id\":\"sess-active-1\",\"cwd\":\"$WT\",\"tool_name\":\"Write\",\"tool_input\":{\"file_path\":\"$WT/README.md\"}}")
assert_eq "guard allows write in worktree" "" "$out"

# 5. guard-main-checkout.sh — allows parallel session with different session_id
out=$(bash "$ROOT/hooks/guard-main-checkout.sh" <<< "{\"session_id\":\"sess-other-99\",\"cwd\":\"$REPO\",\"tool_name\":\"Write\",\"tool_input\":{\"file_path\":\"$REPO/README.md\"}}")
assert_eq "guard allows different session_id in main checkout" "" "$out"

# 6. statusline.sh — renders active flow
sl=$(bash "$ROOT/scripts/statusline.sh" <<< "{\"workspace\":{\"current_dir\":\"$REPO\"},\"model\":{\"display_name\":\"Opus\"}}")
assert_contains "statusline shows active flow" "deliver DEMO-1" "$sl"

# 7. Completed flow (done: true) is neither shown in statusline nor blocks guard
jq '.done = true' "$PROGRESS" > "$PROGRESS.tmp" && mv "$PROGRESS.tmp" "$PROGRESS"
out=$(bash "$ROOT/hooks/guard-main-checkout.sh" <<< "{\"session_id\":\"sess-active-1\",\"cwd\":\"$REPO\",\"tool_name\":\"Write\",\"tool_input\":{\"file_path\":\"$REPO/README.md\"}}")
assert_eq "guard allows main checkout when done=true" "" "$out"
sl=$(bash "$ROOT/scripts/statusline.sh" <<< "{\"workspace\":{\"current_dir\":\"$REPO\"},\"model\":{\"display_name\":\"Opus\"}}")
assert_eq "statusline hides done=true flow (1 line only)" "1" "$(printf '%s\n' "$sl" | wc -l | tr -d ' ')"

# 8. Stale flow (>12h mtime) is neither shown in statusline nor blocks guard
jq 'del(.done)' "$PROGRESS" > "$PROGRESS.tmp" && mv "$PROGRESS.tmp" "$PROGRESS"
touch -t 202501010000 "$PROGRESS"
out=$(bash "$ROOT/hooks/guard-main-checkout.sh" <<< "{\"session_id\":\"sess-active-1\",\"cwd\":\"$REPO\",\"tool_name\":\"Write\",\"tool_input\":{\"file_path\":\"$REPO/README.md\"}}")
assert_eq "guard allows main checkout when progress is stale" "" "$out"
sl=$(bash "$ROOT/scripts/statusline.sh" <<< "{\"workspace\":{\"current_dir\":\"$REPO\"},\"model\":{\"display_name\":\"Opus\"}}")
assert_eq "statusline hides stale flow (1 line only)" "1" "$(printf '%s\n' "$sl" | wc -l | tr -d ' ')"

# 9. validate-review-json.sh — valid JSON passes
VALID_REPORT="$WT/.agents/deliver/reports/code-review-1.json"
cat > "$VALID_REPORT" <<'EOF'
{
  "reviewer": "deliver-code-reviewer",
  "verdict": "OBJECTIONS",
  "issues": [
    {
      "id": "CODE-1",
      "severity": "MAJOR",
      "owner": "implementer",
      "location": "src/a.py:10",
      "rule": "Scope discipline",
      "summary": "Out of scope edit",
      "fix": "Revert src/a.py",
      "source": "deliver-code-reviewer"
    }
  ]
}
EOF
rc=0
bash "$ROOT/hooks/validate-review-json.sh" <<< "{\"agent_type\":\"deliver:deliver-code-reviewer\",\"last_assistant_message\":\"Report: $VALID_REPORT verdict OBJECTIONS\"}" || rc=$?
assert_eq "validate-review-json passes on valid report" "0" "$rc"

# 10. validate-review-json.sh — invalid verdict/severity combo fails with exit 2
BAD_REPORT="$WT/.agents/deliver/reports/code-review-bad.json"
jq '.verdict = "NO_OBJECTIONS"' "$VALID_REPORT" > "$BAD_REPORT"
rc=0
bash "$ROOT/hooks/validate-review-json.sh" <<< "{\"agent_type\":\"deliver:deliver-code-reviewer\",\"last_assistant_message\":\"Report: $BAD_REPORT\"}" 2>/dev/null || rc=$?
assert_eq "validate-review-json rejects NO_OBJECTIONS with MAJOR" "2" "$rc"

# 11. validate-review-json.sh — ignores non-reviewer agent
rc=0
bash "$ROOT/hooks/validate-review-json.sh" <<< "{\"agent_type\":\"deliver:deliver-implementer\",\"last_assistant_message\":\"Done\"}" || rc=$?
assert_eq "validate-review-json ignores implementer" "0" "$rc"

# 12. Portable CLI bin/validate-review-json.sh directly
rc=0
bash "$ROOT/bin/validate-review-json.sh" "$VALID_REPORT" || rc=$?
assert_eq "bin/validate-review-json passes on valid report" "0" "$rc"
rc=0
bash "$ROOT/bin/validate-review-json.sh" "$BAD_REPORT" 2>/dev/null || rc=$?
assert_eq "bin/validate-review-json rejects invalid report" "1" "$rc"

# 13. Neutral .agents/worktrees/ path is allowed by check-main-checkout.sh
WT2="$REPO/.agents/worktrees/feature+neutral"
git -C "$REPO" worktree add -q "$WT2" -b feature/neutral
mkdir -p "$WT2/.agents/deliver"
cat > "$WT2/.agents/deliver/progress.json" <<'EOF'
{"flow":"deliver NEUTRAL-1","session_id":"sess-neutral","steps":["implement"],"current":1,"note":"ok"}
EOF
rc=0
bash "$ROOT/bin/check-main-checkout.sh" "$WT2/README.md" "sess-neutral" "$WT2" >/dev/null || rc=$?
assert_eq "bin/check-main-checkout allows .agents/worktrees/ write" "0" "$rc"
rc=0
bash "$ROOT/bin/check-main-checkout.sh" "$REPO/README.md" "sess-neutral" "$REPO" >/dev/null || rc=$?
assert_eq "bin/check-main-checkout blocks main checkout for .agents/worktrees/ flow" "2" "$rc"

# 14. validate-review-json.sh — correctness reviewer confidence rules
CORR_VALID="$WT/.agents/deliver/reports/correctness-valid.json"
cat > "$CORR_VALID" <<'EOF'
{
  "reviewer": "deliver-correctness-reviewer",
  "verdict": "OBJECTIONS",
  "issues": [
    {
      "id": "CORR-1",
      "severity": "BLOCKER",
      "owner": "implementer",
      "location": "src/a.py:43",
      "rule": "Contract B2",
      "summary": "Scope bypass or nil dereference in handler",
      "fix": "Validate input before dereferencing",
      "source": "deliver-correctness-reviewer",
      "confidence": "CONFIRMED"
    },
    {
      "id": "CORR-2",
      "severity": "MINOR",
      "owner": "tester",
      "location": "tests/test_a.py:12",
      "rule": "Edge case",
      "summary": "Missing boundary check for empty input",
      "fix": "Add empty input test case",
      "source": "deliver-correctness-reviewer",
      "confidence": "PLAUSIBLE"
    }
  ]
}
EOF
rc=0
bash "$ROOT/hooks/validate-review-json.sh" <<< "{\"agent_type\":\"deliver:deliver-correctness-reviewer\",\"last_assistant_message\":\"Report: $CORR_VALID\"}" || rc=$?
assert_eq "validate-review-json passes on valid correctness report" "0" "$rc"

CORR_BAD="$WT/.agents/deliver/reports/correctness-bad.json"
jq '.issues[1].severity = "MAJOR"' "$CORR_VALID" > "$CORR_BAD"
rc=0
bash "$ROOT/hooks/validate-review-json.sh" <<< "{\"agent_type\":\"deliver:deliver-correctness-reviewer\",\"last_assistant_message\":\"Report: $CORR_BAD\"}" 2>/dev/null || rc=$?
assert_eq "validate-review-json rejects PLAUSIBLE with MAJOR" "2" "$rc"

# 15. merge-review-reports.sh — deduplicates overlapping findings and merges distinct ones
CODE_RPT="$WT/.agents/deliver/reports/merge-code.json"
CORR_RPT="$WT/.agents/deliver/reports/merge-corr.json"
MERGED_RPT="$WT/.agents/deliver/reports/merged-out.json"
cat > "$CODE_RPT" <<'EOF'
{
  "reviewer": "deliver-code-reviewer",
  "diff_base": "origin/main",
  "verdict": "OBJECTIONS",
  "issues": [
    {
      "id": "CODE-1",
      "severity": "MAJOR",
      "owner": "implementer",
      "location": "src/a.py:42",
      "rule": "Contract B2",
      "summary": "Handler bypasses input validation before dereferencing",
      "fix": "Validate input",
      "source": "deliver-code-reviewer"
    },
    {
      "id": "CODE-2",
      "severity": "MAJOR",
      "owner": "implementer",
      "location": "src/unused.py:5",
      "rule": "Scope discipline",
      "summary": "Unrelated edit outside scope_paths",
      "fix": "Revert src/unused.py",
      "source": "deliver-code-reviewer"
    }
  ],
  "positive_notes": ["Clean module layout"]
}
EOF
cat > "$CORR_RPT" <<'EOF'
{
  "reviewer": "deliver-correctness-reviewer",
  "diff_base": "origin/main",
  "verdict": "OBJECTIONS",
  "issues": [
    {
      "id": "CORR-1",
      "severity": "BLOCKER",
      "owner": "implementer",
      "location": "src/a.py:43",
      "rule": "Contract B2",
      "summary": "Handler bypasses input validation before dereferencing payload",
      "fix": "Add guard in handler",
      "source": "deliver-correctness-reviewer",
      "confidence": "CONFIRMED"
    },
    {
      "id": "CORR-2",
      "severity": "MINOR",
      "owner": "tester",
      "location": "tests/test_a.py:20",
      "rule": "Edge case",
      "summary": "Empty string case not asserted",
      "fix": "Add assertion for empty string",
      "source": "deliver-correctness-reviewer",
      "confidence": "PLAUSIBLE"
    }
  ],
  "positive_notes": ["Good error wrapping"]
}
EOF
bash "$ROOT/bin/merge-review-reports.sh" "$MERGED_RPT" "$CODE_RPT" "$CORR_RPT"
assert_eq "merged report collapses duplicate to 3 issues" "3" "$(jq '.issues | length' "$MERGED_RPT")"
assert_eq "merged duplicate keeps higher severity BLOCKER" "BLOCKER" "$(jq -r '.issues[0].severity' "$MERGED_RPT")"
assert_eq "merged duplicate records both sources" "2" "$(jq '.issues[0].sources | length' "$MERGED_RPT")"
assert_eq "merged distinct tester issue preserves owner" "tester" "$(jq -r '.issues[2].owner' "$MERGED_RPT")"
assert_eq "merged distinct tester issue preserves source" "deliver-correctness-reviewer" "$(jq -r '.issues[2].source' "$MERGED_RPT")"
assert_eq "merged verdict is OBJECTIONS" "OBJECTIONS" "$(jq -r '.verdict' "$MERGED_RPT")"

# 16. merge-review-reports.sh — two clean reports produce NO_OBJECTIONS
CLEAN1="$WT/.agents/deliver/reports/clean1.json"
CLEAN2="$WT/.agents/deliver/reports/clean2.json"
CLEAN_MERGED="$WT/.agents/deliver/reports/clean-merged.json"
echo '{"reviewer":"deliver-code-reviewer","verdict":"NO_OBJECTIONS","issues":[]}' > "$CLEAN1"
echo '{"reviewer":"deliver-correctness-reviewer","verdict":"NO_OBJECTIONS","issues":[]}' > "$CLEAN2"
bash "$ROOT/bin/merge-review-reports.sh" "$CLEAN_MERGED" "$CLEAN1" "$CLEAN2"
assert_eq "merged clean reports yield NO_OBJECTIONS" "NO_OBJECTIONS" "$(jq -r '.verdict' "$CLEAN_MERGED")"

# 17. notify-gate.sh — dry-run formats all 4 events cleanly (<=180 chars) and rejects unknown
for ev in gate-a gate-b cycle-limit pipeline-failed; do
  n_out=$(DELIVER_NOTIFY_DRY_RUN=1 bash "$ROOT/bin/notify-gate.sh" "$ev" "DEMO-1" 'job "lint" failed')
  assert_contains "notify-gate $ev includes ticket prefix" "deliver [DEMO-1]:" "$n_out"
  assert_contains "notify-gate $ev includes waiting marker" "ждёт тебя" "$n_out"
  msg_part="${n_out#Deliver — ждёт тебя: }"
  if [ "${#msg_part}" -le 180 ]; then
    echo "PASS: notify-gate $ev length <= 180 (${#msg_part})"
    PASS=$((PASS + 1))
  else
    echo "FAIL: notify-gate $ev length > 180 (${#msg_part})" >&2
    FAIL=$((FAIL + 1))
  fi
done
rc=0
DELIVER_NOTIFY_DRY_RUN=1 bash "$ROOT/bin/notify-gate.sh" "unknown-event" "DEMO-1" 2>/dev/null || rc=$?
assert_eq "notify-gate rejects invalid event" "1" "$rc"

# 18. route-steps.sh — builds valid step arrays for all routes and orders
steps_spec=$(bash "$ROOT/bin/route-steps.sh" spec code-first)
assert_eq "route-steps spec code-first has 12 steps" "12" "$(jq 'length' <<<"$steps_spec")"
assert_eq "route-steps spec code-first step 7 is implement" "implement" "$(jq -r '.[6]' <<<"$steps_spec")"

steps_tf=$(bash "$ROOT/bin/route-steps.sh" spec tests-first)
assert_eq "route-steps spec tests-first step 7 is tests (red)" "tests (red)" "$(jq -r '.[6]' <<<"$steps_tf")"
assert_eq "route-steps spec tests-first step 8 is implement" "implement" "$(jq -r '.[7]' <<<"$steps_tf")"

steps_proto=$(bash "$ROOT/bin/route-steps.sh" prototype-first)
assert_eq "route-steps prototype-first has 14 steps" "14" "$(jq 'length' <<<"$steps_proto")"
assert_eq "route-steps prototype-first has spike" "spike" "$(jq -r '.[3]' <<<"$steps_proto")"

steps_cf=$(bash "$ROOT/bin/route-steps.sh" contract-first)
assert_eq "route-steps contract-first has 14 steps" "14" "$(jq 'length' <<<"$steps_cf")"
assert_eq "route-steps contract-first has contract" "contract" "$(jq -r '.[3]' <<<"$steps_cf")"
assert_eq "route-steps contract-first has gate after contract" "your review" "$(jq -r '.[4]' <<<"$steps_cf")"

steps_light=$(bash "$ROOT/bin/route-steps.sh" light code-first)
assert_eq "route-steps light code-first has 8 steps" "8" "$(jq 'length' <<<"$steps_light")"
assert_eq "route-steps light code-first step 3 is implement" "implement" "$(jq -r '.[2]' <<<"$steps_light")"

steps_light_bug=$(bash "$ROOT/bin/route-steps.sh" light tests-first)
assert_eq "route-steps light tests-first has 8 steps" "8" "$(jq 'length' <<<"$steps_light_bug")"
assert_eq "route-steps light tests-first step 3 is tests (red)" "tests (red)" "$(jq -r '.[2]' <<<"$steps_light_bug")"
assert_eq "route-steps light tests-first step 4 is implement" "implement" "$(jq -r '.[3]' <<<"$steps_light_bug")"

for r_steps in "$steps_spec" "$steps_tf" "$steps_proto" "$steps_cf" "$steps_light" "$steps_light_bug"; do
  assert_eq "route includes your review" "true" "$(jq 'index("your review") != null' <<<"$r_steps")"
  assert_eq "route includes mr" "true" "$(jq 'index("mr") != null' <<<"$r_steps")"
done

rc=0
bash "$ROOT/bin/route-steps.sh" unknown-route 2>/dev/null || rc=$?
assert_eq "route-steps rejects unknown route" "1" "$rc"

# 19. statusline renders 14-step prototype-first progress cleanly
rm -f "$WT2/.agents/deliver/progress.json"
jq -n --argjson steps "$steps_proto" '{flow:"deliver PROTO-1",session_id:"sess-proto",steps:$steps,current:4,note:"spiking UI"}' > "$PROGRESS"
sl_proto=$(bash "$ROOT/scripts/statusline.sh" <<< "{\"workspace\":{\"current_dir\":\"$REPO\"},\"model\":{\"display_name\":\"Opus\"}}")
assert_contains "statusline renders prototype-first [4/14]" "[4/14] spike" "$sl_proto"

# 20. templates/spec.md uses EARS syntax
spec_tpl=$(cat "$ROOT/skills/deliver/templates/spec.md")
assert_contains "spec template uses EARS WHEN" "WHEN " "$spec_tpl"
assert_contains "spec template uses EARS THE SYSTEM SHALL" "THE SYSTEM SHALL" "$spec_tpl"

# 21. watch-pipeline.sh — dry-run supports gitlab and github, rejects unknown forge
watch_sha=0123456789abcdef0123456789abcdef01234567
wp_gl=$(DELIVER_WATCH_DRY_RUN=1 bash "$ROOT/bin/watch-pipeline.sh" gitlab 42 "$watch_sha")
assert_contains "watch-pipeline dry-run gitlab" "DRY_RUN: gitlab 42" "$wp_gl"
wp_gh=$(DELIVER_WATCH_DRY_RUN=1 bash "$ROOT/bin/watch-pipeline.sh" github 17 30 10)
assert_contains "watch-pipeline dry-run github" "DRY_RUN: github 17 interval=30 max=10" "$wp_gh"
rc=0
DELIVER_WATCH_DRY_RUN=1 bash "$ROOT/bin/watch-pipeline.sh" bitbucket 1 2>/dev/null || rc=$?
assert_eq "watch-pipeline rejects unknown forge" "1" "$rc"

# 22. check-main-checkout.sh exits 0 on non-git directory
NONGIT_DIR="$TMPDIR_TEST/non-git"
mkdir -p "$NONGIT_DIR"
rc=0
bash "$ROOT/bin/check-main-checkout.sh" "$NONGIT_DIR/file.txt" "sess-active-1" "$NONGIT_DIR" >/dev/null || rc=$?
assert_eq "check-main-checkout exits 0 on non-git path" "0" "$rc"

# 23. lib/active-flow.sh matches child_session_ids and prefers freshest worktree
cat > "$PROGRESS" <<'EOF'
{"flow":"deliver OLD-1","session_id":"sess-parent","child_session_ids":["sess-child-1"],"steps":["implement"],"current":1,"note":"old"}
EOF
cat > "$WT2/.agents/deliver/progress.json" <<'EOF'
{"flow":"deliver NEW-2","session_id":"sess-parent","child_session_ids":["sess-child-2"],"steps":["tests"],"current":1,"note":"new"}
EOF
python3 -c 'import os, sys, time; now = time.time(); os.utime(sys.argv[1], (now - 600, now - 600)); os.utime(sys.argv[2], (now - 60, now - 60))' "$PROGRESS" "$WT2/.agents/deliver/progress.json"
found_child=$(bash -c 'source "$1/lib/active-flow.sh"; deliver_find_active_progress "$2" "sess-child-1"' _ "$ROOT" "$REPO")
expected_child="$(cd -P "$WT" && pwd -P)/.agents/deliver/progress.json"
assert_eq "active-flow matches child_session_ids" "$expected_child" "$found_child"
found_freshest=$(bash -c 'source "$1/lib/active-flow.sh"; deliver_find_active_progress "$2" "sess-parent"' _ "$ROOT" "$REPO")
expected_freshest="$(cd -P "$WT2" && pwd -P)/.agents/deliver/progress.json"
assert_eq "active-flow picks freshest among active worktrees" "$expected_freshest" "$found_freshest"
rm -f "$WT2/.agents/deliver/progress.json"

# 24. hooks/validate-review-json.sh extracts file://, bold **...**, report_path=, and relative path with cwd
for msg_fmt in \
  "Report: file://$VALID_REPORT" \
  "Report: **$VALID_REPORT**" \
  "report_path=$VALID_REPORT" \
  "Report: .agents/deliver/reports/code-review-1.json."; do
  rc=0
  bash "$ROOT/hooks/validate-review-json.sh" <<< "{\"agent_type\":\"deliver:deliver-code-reviewer\",\"cwd\":\"$WT\",\"last_assistant_message\":\"$msg_fmt\"}" || rc=$?
  assert_eq "validate-review-json hook parses format: ${msg_fmt%% *}" "0" "$rc"
done

# 25. bin/validate-review-json.sh rejects OBJECTIONS without BLOCKER/MAJOR and correctness issue without confidence
MINOR_OBJ="$WT/.agents/deliver/reports/minor-objections.json"
jq '.verdict = "OBJECTIONS" | .issues[0].severity = "MINOR"' "$VALID_REPORT" > "$MINOR_OBJ"
rc=0
bash "$ROOT/bin/validate-review-json.sh" "$MINOR_OBJ" 2>/dev/null || rc=$?
assert_eq "bin/validate-review-json rejects OBJECTIONS with only MINOR" "1" "$rc"

EMPTY_OBJ="$WT/.agents/deliver/reports/empty-objections.json"
echo '{"reviewer":"deliver-code-reviewer","verdict":"OBJECTIONS","issues":[]}' > "$EMPTY_OBJ"
rc=0
bash "$ROOT/bin/validate-review-json.sh" "$EMPTY_OBJ" 2>/dev/null || rc=$?
assert_eq "bin/validate-review-json rejects OBJECTIONS with empty issues" "1" "$rc"

CORR_NOCONF="$WT/.agents/deliver/reports/corr-noconf.json"
jq 'del(.issues[0].confidence)' "$CORR_VALID" > "$CORR_NOCONF"
rc=0
bash "$ROOT/bin/validate-review-json.sh" "$CORR_NOCONF" 2>/dev/null || rc=$?
assert_eq "bin/validate-review-json rejects correctness issue missing confidence" "1" "$rc"

# 26. merge-review-reports.sh handles file:line:col vs abs path, missing parent dir, and /usr/bin/python3
CODE_POS="$WT/.agents/deliver/reports/pos-code.json"
CORR_POS="$WT/.agents/deliver/reports/pos-corr.json"
MERGED_NESTED="$WT/.agents/deliver/reports/nested/dir/merged-pos.json"
jq '.issues = [.issues[0]] | .issues[0].location = "src/a.py:42:5"' "$CODE_RPT" > "$CODE_POS"
jq '.issues = [.issues[0]] | .issues[0].location = "/repo/src/a.py:43"' "$CORR_RPT" > "$CORR_POS"
if [ -x /usr/bin/python3 ]; then
  PY39_BIN="$TMPDIR_TEST/py39bin"
  mkdir -p "$PY39_BIN"
  ln -s /usr/bin/python3 "$PY39_BIN/python3"
  ln -s "$(command -v jq)" "$PY39_BIN/jq"
  PATH="$PY39_BIN:/bin:/usr/bin" bash "$ROOT/bin/merge-review-reports.sh" "$MERGED_NESTED" "$CODE_POS" "$CORR_POS"
else
  bash "$ROOT/bin/merge-review-reports.sh" "$MERGED_NESTED" "$CODE_POS" "$CORR_POS"
fi
assert_eq "merge-review-reports deduplicates file:line:col vs abs path" "1" "$(jq '.issues | length' "$MERGED_NESTED")"

# 27. statusline.sh handles current: 0, empty model, and invalid JSON stdin cleanly
cat > "$PROGRESS" <<'EOF'
{"flow":"deliver ZERO-1","session_id":"sess-z","steps":["intake","mr"],"current":0,"note":"starting"}
EOF
sl_zero=$(bash "$ROOT/scripts/statusline.sh" <<< "{\"workspace\":{\"current_dir\":\"$REPO\"},\"model\":{\"display_name\":\"\"}}" 2>"$TMPDIR_TEST/sl.err")
assert_eq "statusline has no stderr on empty model" "" "$(cat "$TMPDIR_TEST/sl.err")"
if [[ "$sl_zero" == *"[0/2] mr"* ]]; then
  echo "FAIL: statusline current=0 picked last step 'mr'" >&2
  FAIL=$((FAIL + 1))
else
  echo "PASS: statusline current=0 does not pick 'mr'"
  PASS=$((PASS + 1))
fi
sl_zero_line1="${sl_zero%%$'\n'*}"
if [[ "$sl_zero_line1" == *' · repo'* ]]; then
  echo "FAIL: statusline empty model produced leading separator ($sl_zero_line1)" >&2
  FAIL=$((FAIL + 1))
else
  echo "PASS: statusline empty model has no leading separator"
  PASS=$((PASS + 1))
fi
sl_bad_err="$TMPDIR_TEST/sl_bad.err"
bash "$ROOT/scripts/statusline.sh" <<< "not-json" >/dev/null 2>"$sl_bad_err" || true
assert_eq "statusline silences stderr on invalid JSON stdin" "" "$(cat "$sl_bad_err")"

# 28. watch-pipeline.sh rejects non-numeric interval / max_iters
rc=0
DELIVER_WATCH_DRY_RUN=1 bash "$ROOT/bin/watch-pipeline.sh" gitlab 42 "$watch_sha" abc 10 2>/dev/null || rc=$?
assert_eq "watch-pipeline rejects non-numeric interval" "1" "$rc"
rc=0
DELIVER_WATCH_DRY_RUN=1 bash "$ROOT/bin/watch-pipeline.sh" github 17 30 0 2>/dev/null || rc=$?
assert_eq "watch-pipeline rejects zero max_iters" "1" "$rc"

# 29. render-antigravity-agents.sh renders all 5 agents cleanly
AGY_OUT="$TMPDIR_TEST/agy-agents"
bash "$ROOT/scripts/render-antigravity-agents.sh" "$ROOT/agents" "$AGY_OUT"
assert_eq "render-antigravity-agents produces 5 files" "5" "$(ls -1 "$AGY_OUT"/*.md | wc -l | tr -d ' ')"
for ag in deliver-spec-reviewer deliver-implementer deliver-tester deliver-code-reviewer deliver-correctness-reviewer; do
  rendered=$(cat "$AGY_OUT/${ag}.md")
  assert_contains "antigravity $ag has subagent: true" "subagent: true" "$rendered"
  assert_contains "antigravity $ag has mainAgent: false" "mainAgent: false" "$rendered"
  if [[ "$rendered" == *$'\nmodel:'* ]]; then
    echo "FAIL: antigravity $ag should not contain model:" >&2
    FAIL=$((FAIL + 1))
  else
    echo "PASS: antigravity $ag omits model:"
    PASS=$((PASS + 1))
  fi
done

# 30. install.sh in fake HOME sets up antigravity rendered agents, codex/kimi-code lib symlinks
FAKEHOME="$TMPDIR_TEST/fakehome"
mkdir -p "$FAKEHOME/.gemini/config/plugins/deliver"
ln -sfn "$ROOT/agents" "$FAKEHOME/.gemini/config/plugins/deliver/agents"
HOME="$FAKEHOME" bash "$ROOT/scripts/install.sh" --target antigravity >/dev/null
HOME="$FAKEHOME" bash "$ROOT/scripts/install.sh" --target codex >/dev/null
HOME="$FAKEHOME" bash "$ROOT/scripts/install.sh" --target kimi-code >/dev/null
if [ ! -L "$FAKEHOME/.gemini/config/plugins/deliver/agents" ] && [ -f "$FAKEHOME/.gemini/config/plugins/deliver/agents/deliver-implementer.md" ]; then
  echo "PASS: install.sh replaced antigravity agents symlink with rendered directory"
  PASS=$((PASS + 1))
else
  echo "FAIL: install.sh did not replace antigravity agents symlink" >&2
  FAIL=$((FAIL + 1))
fi
assert_eq "codex installs current skill" "yes" "$(cmp -s "$ROOT/skills/deliver/SKILL.md" "$FAKEHOME/.codex/skills/deliver/SKILL.md" && echo yes)"
assert_eq "codex install links lib/" "true" "$([ -L "$FAKEHOME/.codex/skills/deliver/lib" ] && echo true || echo false)"
assert_eq "kimi-code install links lib/" "true" "$([ -L "$FAKEHOME/.kimi/skills/deliver/lib" ] && echo true || echo false)"

# 31. evals/04 & 06 scaffolds stage merge+validate scripts; clean specs use EARS
EVAL04_DIR="$TMPDIR_TEST/eval04"
EVAL06_DIR="$TMPDIR_TEST/eval06"
mkdir -p "$EVAL04_DIR" "$EVAL06_DIR"
(cd "$EVAL04_DIR" && bash "$ROOT/evals/04-code-reviewer-findings/scaffold.sh")
(cd "$EVAL06_DIR" && bash "$ROOT/evals/06-delta-review-regression/scaffold.sh")
assert_eq "eval 04 stages merge-review-reports.sh" "true" "$([ -f "$EVAL04_DIR/.agents/deliver/merge-review-reports.sh" ] && echo true || echo false)"
assert_eq "eval 04 stages validate-review-json.sh" "true" "$([ -f "$EVAL04_DIR/.agents/deliver/validate-review-json.sh" ] && echo true || echo false)"
assert_eq "eval 06 stages validate-review-json.sh" "true" "$([ -f "$EVAL06_DIR/.agents/deliver/validate-review-json.sh" ] && echo true || echo false)"
for fixture in "$EVAL04_DIR" "$EVAL06_DIR"; do
  bash "$fixture/.agents/deliver/merge-review-reports.sh" "$fixture/merged.json" "$CODE_POS" "$CORR_POS"
  assert_eq "staged merger works in ${fixture##*/}" 1 "$(jq '.issues | length' "$fixture/merged.json")"
done
assert_contains "clean-small-feature uses EARS" "THE SYSTEM SHALL" "$(cat "$ROOT/evals/fixtures/specs/clean-small-feature.md")"
assert_contains "clean-config-flag uses EARS" "THE SYSTEM SHALL" "$(cat "$ROOT/evals/fixtures/specs/clean-config-flag.md")"
if grep -q '^scaffold_script:' "$ROOT"/evals/*/prompt.md; then
  echo "FAIL: evals/*/prompt.md contains unsupported scaffold_script key" >&2
  FAIL=$((FAIL + 1))
else
  echo "PASS: evals/*/prompt.md has no unsupported scaffold_script key"
  PASS=$((PASS + 1))
fi

# 32. bin/lint-spec.sh — deterministic zero-token spec linting
LINT_DIR="$TMPDIR_TEST/lint"
mkdir -p "$LINT_DIR"

for clean_name in clean-small-feature clean-config-flag; do
  lint_out="$LINT_DIR/${clean_name}.json"
  rc=0
  if [ -x /usr/bin/python3 ] && [ -n "${PY39_BIN:-}" ]; then
    PATH="$PY39_BIN:/bin:/usr/bin" bash "$ROOT/bin/lint-spec.sh" "$ROOT/evals/fixtures/specs/${clean_name}.md" --out "$lint_out" || rc=$?
  else
    bash "$ROOT/bin/lint-spec.sh" "$ROOT/evals/fixtures/specs/${clean_name}.md" --out "$lint_out" || rc=$?
  fi
  assert_eq "lint-spec $clean_name exits 0" "0" "$rc"
  assert_eq "lint-spec $clean_name verdict NO_OBJECTIONS" "NO_OBJECTIONS" "$(jq -r '.verdict' "$lint_out")"
  assert_eq "lint-spec $clean_name has 0 issues" "0" "$(jq '.issues | length' "$lint_out")"
done

LINT_VAGUE="$LINT_DIR/vague.json"
rc=0
bash "$ROOT/bin/lint-spec.sh" "$ROOT/evals/fixtures/specs/defect-vague-scope.md" --out "$LINT_VAGUE" || rc=$?
assert_eq "lint-spec defect-vague-scope exits 1" "1" "$rc"
assert_eq "lint-spec defect-vague-scope flags Derivable scope MAJOR" "true" \
  "$(jq '[.issues[] | select(.rule == "Derivable scope" and .severity == "MAJOR")] | length > 0' "$LINT_VAGUE")"

LINT_BULK="$LINT_DIR/bulk.json"
rc=0
bash "$ROOT/bin/lint-spec.sh" "$ROOT/evals/fixtures/specs/defect-bulk-delete.md" --out "$LINT_BULK" || rc=$?
assert_eq "lint-spec defect-bulk-delete exits 1" "1" "$rc"
assert_eq "lint-spec defect-bulk-delete flags Destructive/bulk MAJOR" "true" \
  "$(jq '[.issues[] | select(.rule == "Destructive / bulk operations" and .severity == "MAJOR")] | length > 0' "$LINT_BULK")"

LINT_UNTEST="$LINT_DIR/untest.json"
rc=0
bash "$ROOT/bin/lint-spec.sh" "$ROOT/evals/fixtures/specs/defect-untestable-b.md" --out "$LINT_UNTEST" || rc=$?
assert_eq "lint-spec defect-untestable-b exits 1" "1" "$rc"
assert_eq "lint-spec defect-untestable-b flags Testable contracts MAJOR" "true" \
  "$(jq '[.issues[] | select(.rule == "Testable contracts" and .severity == "MAJOR")] | length > 0' "$LINT_UNTEST")"

MISSING_SEC="$LINT_DIR/missing-sec.md"
cat > "$MISSING_SEC" <<'EOF'
# Missing sections — TEST-1
## Goal
Do something.
EOF
LINT_MISSING="$LINT_DIR/missing.json"
rc=0
bash "$ROOT/bin/lint-spec.sh" "$MISSING_SEC" --out "$LINT_MISSING" || rc=$?
assert_eq "lint-spec missing section exits 1" "1" "$rc"
assert_eq "lint-spec missing section is BLOCKER" "true" \
  "$(jq '[.issues[] | select(.severity == "BLOCKER")] | length > 0' "$LINT_MISSING")"

PLACEHOLDER_SPEC="$LINT_DIR/placeholder.md"
sed 's/Normalize email on user signup/<task>/' "$ROOT/evals/fixtures/specs/clean-small-feature.md" > "$PLACEHOLDER_SPEC"
LINT_PH="$LINT_DIR/ph.json"
rc=0
bash "$ROOT/bin/lint-spec.sh" "$PLACEHOLDER_SPEC" --out "$LINT_PH" || rc=$?
assert_eq "lint-spec placeholder exits 1" "1" "$rc"
assert_eq "lint-spec placeholder flags No placeholders MAJOR" "true" \
  "$(jq '[.issues[] | select(.rule == "No placeholders" and .severity == "MAJOR")] | length > 0' "$LINT_PH")"

REPO_CLEAN="$LINT_DIR/repo-clean.md"
cat > "$REPO_CLEAN" <<'EOF'
# Custom Repo Spec
## Overview
Custom headings are allowed in repo-workflow mode.
## Rollout
Everything runs safely in batches.
EOF
rc=0
bash "$ROOT/bin/lint-spec.sh" "$REPO_CLEAN" --mode repo-workflow >/dev/null || rc=$?
assert_eq "lint-spec repo-workflow clean exits 0" "0" "$rc"

REPO_BAD="$LINT_DIR/repo-bad.md"
cat > "$REPO_BAD" <<'EOF'
# Custom Repo Spec
## Overview
TODO: finalize rollout.
## Migration
DELETE FROM sessions WHERE expired = true;
EOF
LINT_REPO_BAD="$LINT_DIR/repo-bad.json"
rc=0
bash "$ROOT/bin/lint-spec.sh" "$REPO_BAD" --mode repo-workflow --out "$LINT_REPO_BAD" || rc=$?
assert_eq "lint-spec repo-workflow catches TODO and bulk delete" "2" \
  "$(jq '[.issues[] | select(.severity == "MAJOR")] | length' "$LINT_REPO_BAD")"

# 33. confirmation_pass removed from SKILL.md and agents/*.md
if grep -q 'confirmation_pass' "$ROOT/skills/deliver/SKILL.md" "$ROOT"/agents/*.md; then
  echo "FAIL: confirmation_pass still referenced in SKILL.md or agents/*.md" >&2
  FAIL=$((FAIL + 1))
else
  echo "PASS: confirmation_pass removed from SKILL.md and agents/*.md"
  PASS=$((PASS + 1))
fi

# 34. SKILL.md documents interactive choice tools
skill_text=$(cat "$ROOT/skills/deliver/SKILL.md")
assert_contains "SKILL.md mentions ask_question" "ask_question" "$skill_text"
assert_contains "SKILL.md mentions AskUserQuestion" "AskUserQuestion" "$skill_text"

# 35. SKILL.md compression guard (<= 14000 bytes)
skill_bytes=$(wc -c < "$ROOT/skills/deliver/SKILL.md" | tr -d ' ')
if [ "$skill_bytes" -le 14000 ]; then
  echo "PASS: SKILL.md compressed <= 14000 bytes (${skill_bytes})"
  PASS=$((PASS + 1))
else
  echo "FAIL: SKILL.md exceeds 14000 bytes (${skill_bytes})" >&2
  FAIL=$((FAIL + 1))
fi

source "$ROOT/tests/audit-merge.sh"
source "$ROOT/tests/audit-lint.sh"
source "$ROOT/tests/audit-validation.sh"
source "$ROOT/tests/audit-watch.sh"
source "$ROOT/tests/audit-coverage.sh"

echo "---"
echo "Results: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
