#!/usr/bin/env bash
# Anchor the oracle, its fixtures and the code under test independently.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd -P)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
git -C "$here/../.." archive 72239d5831256c8a9e9bacc83c49cdbfcff894c4 \
  bin lib hooks agents docs skills schemas tests/engine evals/fixtures | tar -xf - -C "$tmp"
python3 -IB "$here/compare.py" "$tmp" "${1:-$here/target/release/deliver-read}" "${@:2}"
