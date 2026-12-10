#!/usr/bin/env bash
# Background-friendly CI pipeline watcher for Step 9 (GitLab MR or GitHub PR).
# Usage: watch-pipeline.sh <gitlab|github> <mr_iid_or_pr_number> [interval_sec] [max_iters]
# Note: max_iters applies to GitLab polling; GitHub uses `gh pr checks --watch`.
set -euo pipefail

forge="${1:-}"
target_id="${2:-}"
interval="${3:-60}"
max_iters="${4:-120}"

if [ -z "$forge" ] || [ -z "$target_id" ]; then
  echo "Usage: watch-pipeline.sh <gitlab|github> <mr_iid_or_pr_number> [interval_sec] [max_iters]" >&2
  exit 1
fi

if ! [[ "$interval" =~ ^[1-9][0-9]*$ ]] || ! [[ "$max_iters" =~ ^[1-9][0-9]*$ ]]; then
  echo "Invalid interval or max_iters: expected positive integers (got interval='$interval', max_iters='$max_iters')" >&2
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
  for cmd in glab jq; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
      echo "Missing required CLI for GitLab pipeline watch: $cmd" >&2
      exit 1
    fi
  done

  s=""
  err_count=0
  for _ in $(seq 1 "$max_iters"); do
    raw=""
    api_err=""
    if raw=$(glab api "projects/:fullpath/merge_requests/${target_id}/pipelines" 2>&1); then
      if jq -e 'type == "array"' >/dev/null 2>&1 <<<"$raw"; then
        err_count=0
        s=$(jq -r '.[0] // empty | "\(.id) \(.status) \(.web_url)"' <<<"$raw")
        case "$s" in
          *" success "*|*" failed "*|*" canceled "*|*" skipped "*|*" manual "*)
            echo "$s"
            exit 0
            ;;
        esac
      else
        err_count=$((err_count + 1))
        api_err="$raw"
      fi
    else
      err_count=$((err_count + 1))
      api_err="$raw"
    fi

    if [ "$err_count" -ge 3 ]; then
      echo "GitLab pipeline watch failed after ${err_count} consecutive API errors: ${api_err}" >&2
      exit 1
    fi
    sleep "$interval"
  done
  echo "timeout: $s"
  exit 0
fi

if ! command -v gh >/dev/null 2>&1; then
  echo "Missing required CLI for GitHub pipeline watch: gh" >&2
  exit 1
fi

gh pr checks "$target_id" --watch --interval "$interval"
