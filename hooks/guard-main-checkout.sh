#!/usr/bin/env bash
# PreToolUse hook for Edit|Write|NotebookEdit.
# Blocks writes to a repo's main checkout ONLY when ALL three conditions hold:
#   1. The repo has an active deliver flow (per lib/active-flow.sh)
#   2. The hook payload's session_id matches the flow's progress.json
#   3. The target path resolves inside the main checkout and NOT under .claude/worktrees/
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/active-flow.sh
source "$SCRIPT_DIR/../lib/active-flow.sh"

input=$(cat)

session_id=$(jq -r '.session_id // empty' <<<"$input" 2>/dev/null || true)
cwd=$(jq -r '.cwd // empty' <<<"$input" 2>/dev/null || true)
file_path=$(jq -r '.tool_input.file_path // .tool_input.notebook_path // empty' <<<"$input" 2>/dev/null || true)

[ -n "$session_id" ] && [ -n "$file_path" ] || exit 0

# Resolve relative paths against hook cwd.
if [[ "$file_path" != /* ]]; then
  [ -n "$cwd" ] || cwd="$PWD"
  file_path="$cwd/$file_path"
fi

# Walk up to the nearest existing parent directory (supports new files & dirs).
probe="$file_path"
suffix=""
while [ ! -d "$probe" ]; do
  base=$(basename "$probe")
  parent=$(dirname "$probe")
  if [ "$parent" = "$probe" ]; then
    exit 0
  fi
  suffix="${base}${suffix:+/$suffix}"
  probe="$parent"
done

canonical_parent=$(cd -P "$probe" 2>/dev/null && pwd -P) || exit 0
if [ -n "$suffix" ]; then
  canonical_target="${canonical_parent%/}/$suffix"
else
  canonical_target="$canonical_parent"
fi

# Determine main checkout root (first entry in git worktree list --porcelain).
main_wt=$(git --no-optional-locks -C "$canonical_parent" worktree list --porcelain 2>/dev/null \
  | sed -n 's/^worktree //p' | head -n 1)
[ -n "$main_wt" ] && [ -d "$main_wt" ] || exit 0
main_wt=$(cd -P "$main_wt" 2>/dev/null && pwd -P) || exit 0

# Condition 3: target must be inside main checkout, excluding .claude/worktrees/ and .git/.
case "$canonical_target" in
  "$main_wt"/.claude/worktrees/*|"$main_wt"/.claude/worktrees)
    exit 0
    ;;
  "$main_wt"/.git/*|"$main_wt"/.git)
    exit 0
    ;;
  "$main_wt"/*|"$main_wt")
    ;;
  *)
    exit 0
    ;;
esac

# Conditions 1 & 2: active flow in this repo matching this session_id.
progress=$(deliver_find_active_progress "$canonical_parent" "$session_id") || exit 0
wt_root="${progress%/.agents/deliver/progress.json}"
wt_root=$(cd -P "$wt_root" 2>/dev/null && pwd -P) || exit 0

# Never block if the active flow itself is somehow rooted at main_wt.
[ "$wt_root" != "$main_wt" ] || exit 0

rel="${canonical_target#"$main_wt"/}"
suggested="${wt_root}/${rel}"
reason="Blocked by deliver worktree guard: active flow for this session is isolated in worktree ${wt_root}. Write to ${suggested} instead of main checkout ${main_wt}."

jq -n --arg reason "$reason" '{
  hookSpecificOutput: {
    hookEventName: "PreToolUse",
    permissionDecision: "deny",
    permissionDecisionReason: $reason
  }
}'
exit 0
