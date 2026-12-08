#!/usr/bin/env bash
# Background-friendly CI pipeline watcher for Step 9 (GitLab MR or GitHub PR).
# Usage: watch-pipeline.sh <gitlab|github> <mr_iid_or_pr_number> [interval_sec] [max_iters]
set -euo pipefail

forge="${1:-}"
target_id="${2:-}"
interval="${3:-60}"
max_iters="${4:-120}"

if [ -z "$forge" ] || [ -z "$target_id" ]; then
  echo "Usage: watch-pipeline.sh <gitlab|github> <mr_iid_or_pr_number> [interval_sec] [max_iters]" >&2
  exit 1
fi

case "$forge" in
  gitlab|github)
    ;;
  *)
    echo "Unknown forge: ${forge} (expected: gitlab, github)" >&2
    exit 1
    ;;
esac

if [ "${DELIVER_WATCH_DRY_RUN:-0}" = "1" ]; then
  printf 'DRY_RUN: %s %s interval=%s max=%s\n' "$forge" "$target_id" "$interval" "$max_iters"
  exit 0
fi

if [ "$forge" = "gitlab" ]; then
  s=""
  for _ in $(seq 1 "$max_iters"); do
    s=$(glab api "projects/:fullpath/merge_requests/${target_id}/pipelines" 2>/dev/null \
      | jq -r '.[0] // empty | "\(.id) \(.status) \(.web_url)"') || true
    case "$s" in
      *" success "*|*" failed "*|*" canceled "*|*" skipped "*|*" manual "*)
        echo "$s"
        exit 0
        ;;
    esac
    sleep "$interval"
  done
  echo "timeout: $s"
  exit 0
fi

gh pr checks "$target_id" --watch --interval "$interval"
