#!/usr/bin/env bash
# Portable main-checkout write check (used by Claude Code hooks and any agent).
# Usage: check-main-checkout.sh <target_path> <session_id> [cwd]
# Exit 0: write is allowed.
# Exit 2: write is blocked (prints human-readable reason on stdout).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/active-flow.sh
source "$SCRIPT_DIR/../lib/active-flow.sh"

file_path="${1:-}"
session_id="${2:-}"
cwd="${3:-$PWD}"

[ -n "$session_id" ] && [ -n "$file_path" ] || exit 0

if [[ "$file_path" != /* ]]; then
  file_path="$cwd/$file_path"
fi

# Walk up to nearest existing parent directory (supports new files & nested dirs).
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
main_wt=""
while IFS= read -r line; do
  if [ -z "$main_wt" ] && [[ "$line" == "worktree "* ]]; then
    main_wt="${line#worktree }"
  fi
done < <(git --no-optional-locks -C "$canonical_parent" worktree list --porcelain 2>/dev/null || true)
[ -n "$main_wt" ] && [ -d "$main_wt" ] || exit 0
main_wt=$(cd -P "$main_wt" 2>/dev/null && pwd -P) || exit 0

# Allow writes inside .agents/worktrees/, .claude/worktrees/, .git/, or outside main_wt.
case "$canonical_target" in
  "$main_wt"/.agents/worktrees/*|"$main_wt"/.agents/worktrees)
    exit 0
    ;;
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

# Check for an active flow in this repo matching session_id.
progress=$(deliver_find_active_progress "$canonical_parent" "$session_id") || exit 0
wt_root="${progress%/.agents/deliver/progress.json}"
wt_root=$(cd -P "$wt_root" 2>/dev/null && pwd -P) || exit 0

[ "$wt_root" != "$main_wt" ] || exit 0

rel="${canonical_target#"$main_wt"/}"
suggested="${wt_root}/${rel}"
printf 'Blocked by deliver worktree guard: active flow for this session is isolated in worktree %s. Write to %s instead of main checkout %s.\n' \
  "$wt_root" "$suggested" "$main_wt"
exit 2
