#!/usr/bin/env bash
# Run only against a trusted, locally built archive. No installer touches the real HOME.
set -Eeuo pipefail
trap 'echo "Failed at line $LINENO" >&2' ERR
tmp=$(mktemp -d)
tmp=$(cd "$tmp" && pwd -P)
trap 'rm -rf "$tmp"' EXIT
archive=$(cd "$(dirname "$1")" && pwd -P)/$(basename "$1")
tar -xzf "$archive" -C "$tmp"
root="$tmp/portable test"
mv "$tmp/deliver" "$root"
tools="$tmp/tools"
mkdir "$tools" "$tmp/home"
for tool in bash git jq dirname basename date stat sed cat cp mv ln mkdir mktemp rm true; do
  path=$(type -P "$tool")
  ln -s "$path" "$tools/$tool"
done
export HOME="$tmp/home" GIT_CONFIG_NOSYSTEM=1 GIT_ALLOW_PROTOCOL=file
git init -q -b main "$tmp/repo"
cd "$tmp/repo"
echo '.agents/' > .gitignore
echo original > product
git add .
git -c user.name=Fixture -c user.email=fixture@example.invalid commit -qm seed
git worktree add -qb feature/demo "$tmp/work"

run() {
  env -i TMPDIR="$tmp" HOME="$HOME" PATH="$tools" GIT_CONFIG_NOSYSTEM=1 \
    PYTHONHOME=/missing PYTHONPATH=/missing GIT_ALLOW_PROTOCOL=file "$@"
}
expect() {
  local status=0 code=$1
  shift
  run "$@" >"$tmp/out" 2>"$tmp/err" || status=$?
  if [[ "$status" != "$code" ]]; then
    echo "$* returned $status, expected $code" >&2
    cat "$tmp/out" "$tmp/err" >&2
    exit 1
  fi
}
run bash -c 'for name in python python3 pip pip3; do if command -v "$name"; then exit 1; fi; done'
install="$root/scripts/install.sh"
skill="$HOME/.codex/skills/deliver"
engine="$skill/bin/deliver-engine"
hooks="$HOME/.codex/hooks.json"
mkdir "$HOME/.codex"
echo '{"hooks":{"UserPromptSubmit":[{"hooks":[{"command":"unrelated"}]}]}}' > "$hooks"
cp "$hooks" "$tmp/original"
expect 0 bash "$install" --target claude
grep -q SKIP "$tmp/err"
for attempt in 1 2; do
  expect 0 bash "$install" --target codex --chat-approvals
  expect 0 bash "$install" --target kimi
  expect 0 bash "$install" --target antigravity
done
cmp "$hooks.before-deliver" "$tmp/original"
jq -e '.hooks.UserPromptSubmit | length == 2 and .[0].hooks[0].command == "unrelated"' "$hooks" >/dev/null
anti="$HOME/.gemini/config/plugins/deliver"
grep -q 'subagent: true' "$anti/agents/deliver-implementer.md"
for dest in "$skill" "$HOME/.kimi/skills/deliver" "$anti"; do
  run "$dest/bin/deliver-engine" mode | jq -e '.mode=="legacy"' >/dev/null
  test -r "$dest/schemas/flow-state-v2.schema.json"
done
run "$root/bin/deliver" mode | jq -e '.mode=="legacy"' >/dev/null
run "$engine" doctor | jq -e '.runtime=="bundled" and .local_tools and .checks.codex_install and .checks.codex_hook_registered' >/dev/null
run "$skill/bin/deliver-metrics" | jq -e '.groups==[]' >/dev/null
run "$skill/bin/route-steps.sh" light > "$tmp/steps"
grep -q 'your review' "$tmp/steps"
echo '# Fixture' > spec.md
expect 1 "$skill/bin/lint-spec.sh" spec.md --out lint.json
jq -e '.verdict=="OBJECTIONS"' lint.json >/dev/null
run "$skill/bin/merge-review-reports.sh" combined.json lint.json
jq -e '.reviewer=="deliver-merged-review"' combined.json >/dev/null
echo 'invalid' > invalid.json
expect 1 "$skill/bin/merge-review-reports.sh" bad.json invalid.json
test ! -e bad.json
expect 1 "$root/bin/watch-pipeline.sh" github 1
grep -q 'Missing required CLI' "$tmp/err"
expect 1 "$root/bin/watch-pipeline.sh" gitlab 1 0123456789012345678901234567890123456789
grep -q 'Missing required CLI' "$tmp/err"

# A linked worktree with a real v2 flow. Commands for the target project see
# neither the bundle's interpreter nor the build host's PATH.
(
  cd "$tmp/work"
  mkdir -p .agents/deliver
  echo 'confirmed plan' > .agents/deliver/plan.md
  echo '{"product":["product"],"tests":["test.sh"],"test":["bash","test.sh"]}' > .agents/deliver/config.json
  run DELIVER_SESSION_ID=fixture "$engine" init --config .agents/deliver/config.json --base main \
    --host claude --route light --class patch --order code-first > "$tmp/start"
  run "$engine" next | jq -e '.step=="implement"' >/dev/null
  run DELIVER_SESSION_ID=fixture "$engine" resume | jq -e '.step=="implement"' >/dev/null
  run "$root/runtime/bin/python3.13" -IBS - "$engine" <<'PY'
import json, statistics, subprocess, sys, time
for cmd in ("mode", "next"):
    times = []
    for _ in range(20):
        start = time.perf_counter_ns()
        raw = subprocess.check_output([sys.argv[1], cmd])
        times.append(round((time.perf_counter_ns()-start)/1e6, 2))
        if cmd == "next" and json.loads(raw)["step"] != "implement":
            raise ValueError("wrong step")
    print(json.dumps(dict(command=cmd, ms=times, median=statistics.median(times), p95=sorted(times)[18])))
PY
  echo updated > product
  flow=$(jq -r .flow_id "$tmp/start")
  run "$engine" event implement --flow "$flow" --rev 0 --id implement > "$tmp/event"
  echo '! command -v python3' > test.sh
  run "$engine" event tests --flow "$flow" --rev 1 --id tests > "$tmp/event"
  run "$engine" event green --flow "$flow" --rev 2 --id green | jq -e '.step=="review"' >/dev/null
)
state="$tmp/work/.agents/deliver/state.json"
cp "$state" "$tmp/saved"
codex=$(jq -r '.hooks.UserPromptSubmit[1].hooks[0].command' "$hooks")
claude=$(jq -r '.hooks.UserPromptSubmit[0].hooks[0].command' "$root/hooks/hooks.json")
run bash -c "$codex" <<<'{}'
run CLAUDE_PLUGIN_ROOT="$root" bash -c "$claude" <<<'{}'
cmp "$state" "$tmp/saved"
event=$(jq -nc --arg cwd "$PWD" '{cwd:$cwd,session_id:"fixture",tool_input:{file_path:"product"},agent_type:"deliver-code-reviewer"}')
guard="$root/hooks/guard-main-checkout.sh"
review="$root/hooks/validate-review-json.sh"
run bash "$guard" <<<"$event" | jq -se 'length==1 and .[0].hookSpecificOutput.permissionDecision=="deny"' >/dev/null
expect 2 bash "$review" <<<"$event"
mkdir -p .agents/deliver/reports
echo '{"verdict":"NO_OBJECTIONS","issues":[]}' > .agents/deliver/reports/test.json
valid=$(jq '.last_assistant_message="report_path: .agents/deliver/reports/test.json"' <<<"$event")
expect 0 bash "$review" <<<"$valid"
run bash "$root/scripts/statusline.sh" <<<"$event" | grep -q '◉'
run CLAUDE_ENV_FILE="$tmp/session" bash "$root/hooks/session-env.sh" <<<"$event"
grep -q fixture "$tmp/session"
for tool in git jq; do
  mv "$tools/$tool" "$tmp/$tool"
  expect 2 bash "$guard" <<<"$event"
  expect 2 bash "$review" <<<"$event"
  expect 1 bash "$install" --target codex
  mv "$tmp/$tool" "$tools/$tool"
done
# A second bundle must not register another handler or destroy local changes.
mkdir "$tmp/upgrade"
tar -xzf "$archive" -C "$tmp/upgrade"
upgrade="$tmp/upgrade/deliver/scripts/install.sh"
cp "$hooks" "$tmp/before"
expect 0 bash "$upgrade" --target codex --chat-approvals
run "$engine" doctor | jq -e '.checks.codex_hook_registered and .checks.codex_install' >/dev/null
expect 0 bash "$install" --target codex --chat-approvals
cmp "$hooks" "$tmp/before"
test "$engine" -ef "$root/bin/deliver-engine"
echo 'local edits' >> "$skill/SKILL.md"
expect 1 bash "$upgrade" --target codex
grep -q 'local edits' "$skill/SKILL.md"
run "$engine" doctor | jq -e '.codex_skill.status=="mismatch"' >/dev/null
mv "$root/runtime" "$root/missing"
expect 127 "$engine" mode
grep -q 'Missing bundled Python' "$tmp/err"
echo 'Portable checks passed'
