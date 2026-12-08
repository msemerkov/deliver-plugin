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
assert_eq "route-steps contract-first has 13 steps" "13" "$(jq 'length' <<<"$steps_cf")"
assert_eq "route-steps contract-first has contract" "contract" "$(jq -r '.[3]' <<<"$steps_cf")"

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
wp_gl=$(DELIVER_WATCH_DRY_RUN=1 bash "$ROOT/bin/watch-pipeline.sh" gitlab 42)
assert_contains "watch-pipeline dry-run gitlab" "DRY_RUN: gitlab 42" "$wp_gl"
wp_gh=$(DELIVER_WATCH_DRY_RUN=1 bash "$ROOT/bin/watch-pipeline.sh" github 17 30 10)
assert_contains "watch-pipeline dry-run github" "DRY_RUN: github 17 interval=30 max=10" "$wp_gh"
rc=0
DELIVER_WATCH_DRY_RUN=1 bash "$ROOT/bin/watch-pipeline.sh" bitbucket 1 2>/dev/null || rc=$?
assert_eq "watch-pipeline rejects unknown forge" "1" "$rc"

# 22. SKILL.md compression guard (<= 14000 bytes)
skill_bytes=$(wc -c < "$ROOT/skills/deliver/SKILL.md" | tr -d ' ')
if [ "$skill_bytes" -le 14000 ]; then
  echo "PASS: SKILL.md compressed <= 14000 bytes (${skill_bytes})"
  PASS=$((PASS + 1))
else
  echo "FAIL: SKILL.md exceeds 14000 bytes (${skill_bytes})" >&2
  FAIL=$((FAIL + 1))
fi

echo "---"
echo "Results: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
