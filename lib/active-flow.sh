#!/usr/bin/env bash
# Shared definition of an "active deliver flow" for statusline.sh and hooks.
# A flow is active iff:
#   1. <worktree>/.agents/deliver/progress.json exists and is valid JSON
#   2. .done != true
#   3. file mtime is younger than DELIVER_FLOW_MAX_AGE_SECONDS (default: 12h)
#   4. its worktree directory exists

DELIVER_FLOW_MAX_AGE_SECONDS="${DELIVER_FLOW_MAX_AGE_SECONDS:-43200}"

deliver_file_mtime() {
  local f="$1" stamp
  # GNU stat -f can print filesystem data even when the BSD form fails.
  if stamp=$(stat -f %m "$f" 2>/dev/null) || stamp=$(stat -c %Y "$f" 2>/dev/null); then
    printf '%s\n' "$stamp"
  else
    echo 0
  fi
}

deliver_is_active_progress() {
  local f="$1"
  local now="${2:-$(date +%s)}"
  [ -f "$f" ] || return 1

  local wt_root="${f%/.agents/deliver/progress.json}"
  [ -d "$wt_root" ] || return 1

  local mtime
  mtime=$(deliver_file_mtime "$f")
  [ -n "$mtime" ] && [ "$mtime" -gt 0 ] || return 1

  local age=$(( now - mtime ))
  if (( age >= DELIVER_FLOW_MAX_AGE_SECONDS )); then
    return 1
  fi

  local done_val
  done_val=$(jq -r 'if type == "object" then (.done // false | tostring) else "invalid" end' "$f" 2>/dev/null) || return 1
  [ "$done_val" != "true" ] && [ "$done_val" != "invalid" ]
}

# Check if a progress.json belongs to a given session_id (checks .session_id
# and optional .child_session_ids array).
deliver_progress_matches_session() {
  local f="$1"
  local sid="$2"
  [ -n "$sid" ] || return 1
  jq -e --arg sid "$sid" '
    (.session_id // "") == $sid
    or ((.child_session_ids // []) | index($sid) != null)
  ' "$f" >/dev/null 2>&1
}

# Find the freshest active progress.json in the git repository containing $1.
# Optional $2: session_id filter — when provided, only flows matching that
# session_id are considered.
# Prints the absolute path to progress.json on stdout, or returns 1 if none.
deliver_find_active_progress() {
  local repo_dir="$1"
  local sid="${2:-}"
  local now
  now=$(date +%s)

  local top
  top=$(git --no-optional-locks -C "$repo_dir" rev-parse --show-toplevel 2>/dev/null) || return 1

  # Prefer current worktree when no session_id filter is specified (statusline).
  if [ -z "$sid" ]; then
    local local_progress="$top/.agents/deliver/progress.json"
    if deliver_is_active_progress "$local_progress" "$now"; then
      printf '%s\n' "$local_progress"
      return 0
    fi
  fi

  local best="" newest=0 wt f m
  while IFS= read -r wt; do
    f="$wt/.agents/deliver/progress.json"
    deliver_is_active_progress "$f" "$now" || continue
    if [ -n "$sid" ]; then
      deliver_progress_matches_session "$f" "$sid" || continue
    fi
    m=$(deliver_file_mtime "$f")
    if (( m > newest )); then
      best="$f"
      newest="$m"
    fi
  done < <(git --no-optional-locks -C "$repo_dir" worktree list --porcelain 2>/dev/null | sed -n 's/^worktree //p')

  [ -n "$best" ] || return 1
  printf '%s\n' "$best"
}
