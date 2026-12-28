#!/usr/bin/env bash
# First execute the standalone smoke test. Only then unpack the #121 runtime
# for Python 2.8 fixtures. No build tools or mounted checkouts in the container.
set -euo pipefail
arch=${1:?expected arm64 or amd64}
case "$arch" in
  arm64) cpu=aarch64 ;;
  amd64) cpu=x86_64 ;;
  *) exit 2 ;;
esac
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cp "$2" "$tmp/reader"
cp "$3" "$tmp/portable.tar.gz"
cd "$(dirname "$0")/../.."
git archive 72239d5831256c8a9e9bacc83c49cdbfcff894c4 \
  bin lib hooks agents docs skills schemas tests/engine evals/fixtures > "$tmp/reference.tar"
COPYFILE_DISABLE=1 tar -cf - evals/rust/smoke.sh evals/rust/compare.py evals/rust/src/steps.json \
  tests/engine/fixture-v2-270.json -C "$tmp" reader reference.tar portable.tar.gz |
  docker run --rm --platform "linux/$arch" --network none --pull=never -i "deliver-121-check:$arch" sh -ec '
    tar -xf -
    if command -v python3; then exit 1; fi
    bash evals/rust/smoke.sh ./reader tests/engine/fixture-v2-270.json
    mkdir oracle
    tar -xf reference.tar -C oracle
    tar -xzf portable.tar.gz deliver/runtime
    ln -s python3.13 deliver/runtime/bin/python3
    export PATH="$PWD/deliver/runtime/bin:$PATH"
    python3 -IB evals/rust/compare.py oracle ./reader
  '
