#!/usr/bin/env bash
# Characterize the published 2.8.0 baseline only. A successful probe means
# the observations match the audit, including known failures of that release.
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd -P)
tmp=$(mktemp -d)
tmp=$(cd "$tmp" && pwd -P)
trap 'rm -rf "$tmp"' EXIT
export HOME="$tmp/home" GIT_CONFIG_NOSYSTEM=1 GIT_ALLOW_PROTOCOL=file
mkdir -p "$HOME" "$tmp/plugin" "$tmp/tools"
ref=72239d5831256c8a9e9bacc83c49cdbfcff894c4
if [[ $# == 0 ]]; then
  git -C "$root" archive "$ref" | tar -xf - -C "$tmp/plugin"
else
  # A trusted local git archive allows an offline container without a checkout.
  test "$(git get-tar-commit-id < "$1")" = "$ref"
  tar -xf "$1" -C "$tmp/plugin"
fi
for tool in bash git jq dirname basename date stat sed cat cp mv ln mkdir mktemp rm; do
  source_path=$(type -P "$tool")
  ln -s "$source_path" "$tmp/tools/$tool"
done
git init -q -b main "$tmp/repo"
cd "$tmp/repo"
git -c user.name=Fixture -c user.email=fixture@example.invalid commit --allow-empty -qm seed
git worktree add -q --detach "$tmp/work"
mkdir -p "$tmp/work/.agents/deliver"
echo '{"session_id":"fixture","done":false,"flow":"audit","current":1,"steps":["test"]}' > "$tmp/work/.agents/deliver/progress.json"
plugin="$tmp/plugin"
install="$plugin/scripts/install.sh"
engine="$plugin/bin/deliver-engine"
probe() {
  local name=$1 expected=$2 pattern=$3 status=0
  shift 3
  env -i HOME="$HOME" PATH="$tmp/tools" GIT_CONFIG_NOSYSTEM=1 GIT_ALLOW_PROTOCOL=file \
    "$@" >"$tmp/out" 2>"$tmp/err" || status=$?
  if [[ "$status" != "$expected" ]] || { [[ -n "$pattern" ]] && ! grep -Fq "$pattern" "$tmp/out" "$tmp/err"; }; then
    echo "$name unexpected status or output ($status)" >&2
    cat "$tmp/out" "$tmp/err" >&2
    exit 1
  fi
  printf '%s\t%s\n' "$name" "$status"
}
probe path 0 restricted bash -c '! command -v python3 && ! command -v python && echo restricted'
probe claude-absent 0 SKIP bash "$install" --target claude
probe codex 0 OK bash "$install" --target codex
probe codex-mode 127 python3 "$HOME/.codex/skills/deliver/bin/deliver-engine" mode
probe codex-chat 127 python3 bash "$install" --target codex --chat-approvals
probe kimi 0 OK bash "$install" --target kimi-code
probe kimi-mode 127 python3 "$HOME/.kimi/skills/deliver/bin/deliver-engine" mode
probe antigravity 127 python3 bash "$install" --target antigravity
test -L "$HOME/.gemini/config/plugins/deliver/plugin.json"
test ! -e "$HOME/.gemini/config/plugins/deliver/bin"
probe wrapper 127 python3 "$plugin/bin/deliver" mode
probe doctor 127 python3 "$engine" doctor
probe steps 127 python3 "$plugin/bin/route-steps.sh" light
probe metrics 127 python3 "$plugin/bin/deliver-metrics"
echo '# Fixture' > spec.md
probe lint 127 python3 "$plugin/bin/lint-spec.sh" spec.md
probe merge 127 python3 "$plugin/bin/merge-review-reports.sh" report.json
event=$(jq -nc --arg cwd "$PWD" '{cwd:$cwd,session_id:"fixture",tool_input:{file_path:"product"},agent_type:"deliver-code-reviewer"}')
guard="$plugin/hooks/guard-main-checkout.sh"
review="$plugin/hooks/validate-review-json.sh"
probe github 1 'Missing required CLI' bash "$plugin/bin/watch-pipeline.sh" github 1
probe gitlab 1 'Missing required CLI' bash "$plugin/bin/watch-pipeline.sh" gitlab 1 0123456789012345678901234567890123456789
probe guard 0 '"deny"' bash "$guard" <<<"$event"
probe missing-report 2 'Invalid reviewer output' bash "$review" <<<"$event"
probe statusline 0 audit bash "$plugin/scripts/statusline.sh" <<<"$event"
mv "$tmp/tools/git" "$tmp/git"
probe no-git-guard 0 '' bash "$guard" <<<"$event"
test ! -s "$tmp/out"
mv "$tmp/git" "$tmp/tools/git"
mv "$tmp/tools/jq" "$tmp/jq"
for hook in "$guard" "$review"; do
  probe "no-jq-$(basename "$hook")" 0 '' bash "$hook" <<<"$event"
  test ! -s "$tmp/out"
done
