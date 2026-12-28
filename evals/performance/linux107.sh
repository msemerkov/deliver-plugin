#!/usr/bin/env bash
# No checkout mounts. Temporary repositories live in the container's writable layer.
set -euo pipefail
cd "$(dirname "$0")/../.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
git archive 72239d5831256c8a9e9bacc83c49cdbfcff894c4 bin lib skills agents schemas hooks docs .claude-plugin tests/engine evals/fixtures > "$tmp/reference.tar"
COPYFILE_DISABLE=1 tar -cf - evals/performance/*.py evals/portability/results121.json \
  evals/rust/{results106.json,compare.py,src/steps.json} evals/results/106/deliver-read-linux-arm64 \
  evals/results/121/deliver-aarch64-unknown-linux-gnu.tar.gz -C "$tmp" reference.tar |
docker run -i --rm --pull=never --network none --cap-drop ALL --security-opt no-new-privileges \
  --platform linux/arm64 deliver-107:arm64 sh -ec '
    tar -xf -
    tar -xf reference.tar
    test "$(uname -m)" = aarch64
    export HOME=/tmp LANG=C.UTF-8
    if [ "$1" = contract ]; then
        tar -xf evals/results/121/*.tar.gz
        python3 -B -m unittest discover -s tests/engine -p test_cli_contract.py
        DELIVER_TEST_CLI=/tmp/deliver/bin/deliver-engine python3 -B -m unittest discover -s tests/engine -p test_cli_contract.py
        python3 -IB evals/rust/compare.py . evals/results/106/deliver-read-linux-arm64
    elif [ "$1" = resume ]; then
        python3 -BS evals/performance/resume107.py
    else
        python3 -BS evals/performance/operations107.py --reference reference.tar "$@"
    fi
  ' _ "$@"
