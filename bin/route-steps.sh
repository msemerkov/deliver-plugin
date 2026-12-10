#!/usr/bin/env bash
# Print the JSON steps array for .agents/deliver/progress.json given a route
# and optional spec_order (code-first | tests-first).
# Usage: route-steps.sh <spec|prototype-first|contract-first|light> [code-first|tests-first]
set -euo pipefail

route="${1:-}"
order="${2:-code-first}"

if [ -z "$route" ]; then
  echo "Usage: route-steps.sh <spec|prototype-first|contract-first|light> [code-first|tests-first]" >&2
  exit 1
fi

case "$order" in
  code-first)
    impl_pair='"implement","tests"'
    ;;
  tests-first)
    impl_pair='"tests (red)","implement"'
    ;;
  *)
    echo "Unknown spec_order: ${order} (expected: code-first, tests-first)" >&2
    exit 1
    ;;
esac

case "$route" in
  spec)
    printf '["intake","worktree","classify","spec draft","spec review","your review",%s,"green loop","code review","your review","mr"]\n' "$impl_pair"
    ;;
  prototype-first)
    printf '["intake","worktree","classify","spike","your review","spec draft","spec review","your review",%s,"green loop","code review","your review","mr"]\n' "$impl_pair"
    ;;
  contract-first)
    printf '["intake","worktree","classify","contract","your review","spec draft","spec review","your review",%s,"green loop","code review","your review","mr"]\n' "$impl_pair"
    ;;
  light)
    printf '["intake+plan","worktree",%s,"green loop","code review","your review","mr"]\n' "$impl_pair"
    ;;
  *)
    echo "Unknown route: ${route} (expected: spec, prototype-first, contract-first, light)" >&2
    exit 1
    ;;
esac
