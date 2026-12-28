#!/bin/bash
# Keep the raw streams independent until all commands have finished successfully.
set -euo pipefail
out=${1:?new results directory}
mkdir "$out"
out=$(cd "$out" && pwd -P)
cd "$(dirname "$0")/../.."
test "$(uname -sm)" = "Darwin arm64"
rev=72239d5831256c8a9e9bacc83c49cdbfcff894c4
test "$(git rev-parse HEAD)" = "$rev"
git diff --exit-code "$rev" -- bin lib tests/engine
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
archive=deliver-aarch64-apple-darwin.tar.gz
reader=deliver-read-macos-arm64
(cd evals/results/121 && grep "  $archive$" SHA256SUMS | shasum -a 256 -c -)
(cd evals/results/106 && grep "  $reader$" SHA256SUMS | shasum -a 256 -c -)
tar -xf "evals/results/121/$archive" -C "$tmp"
unset DELIVER_TEST_CLI
{
    python3 -B -m unittest discover -s tests/engine -p test_cli_contract.py
    DELIVER_TEST_CLI="$tmp/deliver/bin/deliver-engine" python3 -B -m unittest discover -s tests/engine -p test_cli_contract.py
    bash evals/rust/check.sh "evals/results/106/$reader"
} > "$out/contract.txt" 2>&1
here=$PWD/evals/performance
git archive "$rev" bin lib skills agents schemas hooks docs .claude-plugin > "$tmp/reference.tar"
python3 -BS "$here/operations107.py" 12 1000 10000 100000 > "$out/arm64.jsonl"
(cd "$tmp" && python3 -BS "$here/resume107.py") > "$out/resume.jsonl"
python3 -BS "$here/operations107.py" --checkout 1000 10000 100000 >> "$out/arm64.jsonl"
