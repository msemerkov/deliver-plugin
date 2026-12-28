#!/usr/bin/env bash
# Run only in the temporary staging directory created by check122.sh.
set -Eeuo pipefail
trap 'echo "Failed at line $LINENO" >&2' ERR
base=$(pwd -P)
tmp=$(mktemp -d "$base/run.XXXXXX")
export HOME="$tmp/home" GIT_CONFIG_NOSYSTEM=1 GIT_ALLOW_PROTOCOL=file
tools="$tmp/tools"
old="$tmp/portable 27"
new="$tmp/portable 28"
mkdir "$tools" "$HOME" "$tmp/old"
tar -xzf current.tar.gz -C "$tmp"
tar -xzf previous.tar.gz -C "$tmp/old"
mv "$tmp/deliver" "$new"
mv "$tmp/old/deliver" "$old"
cp -R "$new/runtime" "$old/runtime"
test "$(id -u)" != 0
echo "$(uname -sm) uid=$(id -u)"
for tool in bash git jq dirname basename date stat sed cat cp mv ln mkdir mktemp rm true; do
  ln -s "$(type -P "$tool")" "$tools/$tool"
done
run() {
  env -i HOME="$HOME" TMPDIR="$tmp" PATH="$tools" GIT_CONFIG_NOSYSTEM=1 GIT_ALLOW_PROTOCOL=file "$@"
}
expect() {
  local rc=0 wanted=$1
  shift
  run "$@" > "$tmp/out" 2> "$tmp/err" || rc=$?
  if [[ $rc != "$wanted" ]]; then
    echo "$* returned $rc, expected $wanted" >&2
    cat "$tmp/out" "$tmp/err" >&2
    exit 1
  fi
}
run bash -c 'for name in python python3 pip pip3 gcc clang cc cargo rustc brew apt dpkg sudo; do
  if command -v "$name"; then exit 1; fi
done'
git init -qb main "$tmp/main"
cd "$tmp/main"
echo '.agents/' > .gitignore
echo original > product
git add .
git -c user.name=Fixture -c user.email=fixture@example.invalid commit -qm seed
git worktree add -qb feature/demo "$tmp/work"
cd "$tmp/work"
skill="$HOME/.codex/skills/deliver"
engine="$skill/bin/deliver-engine"
hooks="$HOME/.codex/hooks.json"
kimi="$HOME/.kimi/skills/deliver"
modern="$HOME/.kimi-code/skills/deliver"
anti="$HOME/.gemini/config/plugins/deliver"
mkdir "$HOME/.codex"
echo '{"hooks":{"UserPromptSubmit":[{"hooks":[{"command":"unrelated"}]}]}}' > "$hooks"
cp "$hooks" "$tmp/original"
install_all() {
  expect 0 bash "$1/scripts/install.sh" --target all --chat-approvals
  grep -q SKIP "$tmp/err"
  cmp "$hooks.before-deliver" "$tmp/original"
  jq -e '.hooks.UserPromptSubmit | length==2 and .[0].hooks[0].command=="unrelated"' "$hooks" >/dev/null
}
verify() {
  local root=$1 step=$2 rev=$3 dest
  cmp "$skill/SKILL.md" "$root/skills/deliver/SKILL.md"
  test "$modern/SKILL.md" -ef "$root/skills/deliver/SKILL.md"
  test "$kimi/SKILL.md" -ef "$root/skills/deliver/SKILL.md"
  test "$anti/agents" -ef "$root/adapters/antigravity/agents"
  for dest in "$skill" "$kimi" "$modern"; do
    if [[ -d "$root/skills/deliver/references" ]]; then
      test "$dest/references" -ef "$root/skills/deliver/references"
    else
      test ! -L "$dest/references"
    fi
  done
  for dest in "$skill" "$kimi" "$modern" "$anti"; do
    test "$dest/bin/deliver-engine" -ef "$root/bin/deliver-engine"
    test "$dest/schemas" -ef "$root/schemas"
    run "$dest/bin/deliver-engine" next | jq -e --arg s "$step" '.step==$s' >/dev/null
  done
  run "$engine" doctor | jq -e '.checks.codex_install and .checks.codex_hook_registered and .checks.python3 and .codex_hook.status=="unknown" and .checks.codex_hook_trusted==false' >/dev/null
  run bash -c "$(jq -r '.hooks.UserPromptSubmit[1].hooks[0].command' "$hooks")" <<<'{}'
  cmp "$state" "$tmp/saved"
  run DELIVER_SESSION_ID=fixture "$engine" resume | jq -e --arg s "$step" --arg f "$flow" --argjson r "$rev" \
    '.step==$s and .flow_id==$f and .revision==$r' >/dev/null
}
install_all "$old"
mkdir -p .agents/deliver
echo 'confirmed plan' > .agents/deliver/plan.md
echo '{"product":["product"],"tests":["test.sh"],"test":["bash","test.sh"]}' > .agents/deliver/config.json
run DELIVER_SESSION_ID=fixture "$engine" init --config .agents/deliver/config.json --base main \
  --host claude --route light --class patch --order code-first > "$tmp/start"
flow=$(jq -er .flow_id "$tmp/start")
state=.agents/deliver/state.json
cp "$state" "$tmp/saved"
verify "$old" implement 0
echo '2.7 active'
# Replacing a locally maintained file must be refused before touching other links.
for target in kimi antigravity; do
  local_file="$kimi/SKILL.md"
  if [[ $target == antigravity ]]; then local_file="$anti/plugin.json"; fi
  mv "$local_file" "$tmp/link"
  echo local > "$local_file"
  expect 1 bash "$new/scripts/install.sh" --target "$target"
  grep -q 'Preserve local files' "$tmp/err"
  test "$(cat "$local_file")" = local
  mv -f "$tmp/link" "$local_file"
done
# No prior Rust release. Test a file swap and recovery using the same build.
reader="$tmp/deliver-read"
cp "$base/reader" "$reader"
check_reader() {
  run "$reader" validate-state | jq -e --arg f "$flow" '.flow_id==$f and .revision==0' >/dev/null
  run "$reader" next | jq -e '.step=="implement" and .expected==["implement","invalidate","abort"]' >/dev/null
  run "$reader" snapshot > "$tmp/full"
  run "$reader" snapshot --inspect > "$tmp/inspect"
  cmp "$tmp/full" "$tmp/inspect"
  cmp "$state" "$tmp/saved"
}
check_reader
cp "$reader" "$tmp/backup"
cp "$base/reader" "$tmp/staged"
mv "$tmp/staged" "$reader"
check_reader
mv "$tmp/backup" "$reader"
check_reader
for cmd in mode doctor resume ship; do
  expect 1 "$reader" "$cmd"
  jq -e '.reason=="unsupported_command"' "$tmp/err" >/dev/null
done
echo 'Rust copy, replace, restore'
# The failing ln creates the staged pointer before reporting an error.
cp "$hooks" "$tmp/before"
mv "$tools/ln" "$tools/real-ln"
printf '#!/usr/bin/env bash\nreal-ln "$@"\nexit 73\n' > "$tools/ln"
chmod +x "$tools/ln"
expect 73 bash "$new/scripts/install.sh" --target antigravity
mv -f "$tools/real-ln" "$tools/ln"
test "$anti/plugin.json" -ef "$old/adapters/antigravity/plugin.json"
test "$anti/bin" -ef "$old/bin"
cmp "$hooks" "$tmp/before"
verify "$old" implement 0
echo 'interruption preserved 2.7 links'
install_all "$new"
verify "$new" implement 0
echo '2.8 active'
run "$engine" doctor | jq -e '.runtime=="bundled" and .local_tools' >/dev/null
run "$skill/bin/deliver-metrics" > "$tmp/metrics"
run "$new/bin/notify-gate.sh" gate-a demo | grep -q demo
check_reader
main="$tmp/main"
event=$(jq -nc --arg cwd "$main" '{cwd:$cwd,session_id:"fixture",tool_input:{file_path:"product"},agent_type:"deliver-code-reviewer"}')
manifest="$new/hooks/hooks.json"
guard=$(jq -er '.hooks.PreToolUse[0].hooks[0].command' "$manifest")
review=$(jq -er '.hooks.SubagentStop[0].hooks[0].command' "$manifest")
chat=$(jq -er '.hooks.UserPromptSubmit[0].hooks[0].command' "$manifest")
hook() {
  expect "$1" CLAUDE_PLUGIN_ROOT="$new" /bin/sh -c "$2" <<<"$3"
}
hook 0 "$chat" '{}'
cmp "$state" "$tmp/saved"
hook 0 "$guard" "$event"
jq -se 'length==1 and .[0].hookSpecificOutput.permissionDecision=="deny"' "$tmp/out" >/dev/null
allowed=$(jq --arg work "$PWD/product" '.tool_input.file_path=$work' <<<"$event")
hook 0 "$guard" "$allowed"
test ! -s "$tmp/out"
hook 2 "$review" "$event"
mkdir -p "$main/.agents/deliver/reports"
report="$main/.agents/deliver/reports/test.json"
with_report=$(jq '.last_assistant_message="report_path: .agents/deliver/reports/test.json"' <<<"$event")
retry=$(jq '.stop_hook_active=true' <<<"$with_report")
echo invalid > "$report"
hook 2 "$review" "$with_report"
hook 0 "$review" "$retry"
jq -e '.continue==false and (.stopReason | length>0)' "$tmp/out" >/dev/null
echo '{"verdict":"NO_OBJECTIONS","issues":[]}' > "$report"
hook 0 "$review" "$with_report"
hook 0 "$review" "$retry"
test ! -s "$tmp/out"
echo 'guard and review controls including rejected and corrected retry'
for tool in jq git bash; do
  mv "$tools/$tool" "$tmp/$tool"
  if [[ $tool == bash ]]; then
    rc=2
    install_rc=127
  else
    rc=2
    install_rc=1
  fi
  for target in claude codex kimi antigravity; do
    expect "$install_rc" bash "$new/scripts/install.sh" --target "$target"
  done
  hook "$rc" "$guard" "$event"
  test -s "$tmp/err"
  hook "$rc" "$review" "$with_report"
  test -s "$tmp/err"
  hook 0 "$review" "$retry"
  jq -e '.continue==false and (.stopReason | length>0)' "$tmp/out" >/dev/null
  if [[ $tool == bash ]]; then
    expect 127 "$engine" mode
  else
    run "$engine" doctor | jq -e --arg t "$tool" '.checks[$t]==false and .local_tools==false' >/dev/null
  fi
  if [[ $tool == git ]]; then
    expect 1 "$reader" snapshot
    test ! -s "$tmp/out"
  else
    check_reader
  fi
  mv "$tmp/$tool" "$tools/$tool"
  echo "missing $tool guard/review=$rc retry=rejected install=$install_rc"
done
# A missing tool must block the hook and installation before any writes.
lost=0
for tool in sed stat date basename dirname cat; do
  mv "$tools/$tool" "$tmp/$tool"
  rc=0
  run CLAUDE_PLUGIN_ROOT="$new" /bin/sh -c "$guard" <<<"$event" > "$tmp/out" 2> "$tmp/err" || rc=$?
  decision=$(jq -sr '.[0].hookSpecificOutput.permissionDecision // "none"' "$tmp/out")
  echo "missing $tool guard=$rc decision=$decision"
  if [[ $rc != 2 || ! -s "$tmp/err" ]]; then lost=$((lost+1)); fi
  expect 1 bash "$new/scripts/install.sh" --target codex
  mv "$tmp/$tool" "$tools/$tool"
done
cmp "$state" "$tmp/saved"
echo updated > product
run "$engine" event implement --flow "$flow" --rev 0 --id implement > "$tmp/event"
jq -e '.revision==1 and .step=="tests"' "$state" >/dev/null
cp "$state" "$tmp/saved"
verify "$new" tests 1
install_all "$old"
cmp "$hooks" "$tmp/before"
verify "$old" tests 1
cmp "$state" "$tmp/saved"
cmp "$hooks.before-deliver" "$tmp/original"
test "$(cat product)" = updated
test "$(cat "$main/product")" = original
echo 'rollback preserved revision 1'
echo '! command -v python3' > test.sh
run "$engine" event tests --flow "$flow" --rev 1 --id tests > "$tmp/event"
run "$engine" event green --flow "$flow" --rev 2 --id green | jq -e '.step=="review" and .revision==3' >/dev/null
echo 'continued to review after rollback'
if ((lost)); then
  echo "BLOCKED: $lost guard checks without a blocking decision" >&2
  exit 3
fi
