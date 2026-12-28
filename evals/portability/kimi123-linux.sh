#!/usr/bin/env bash
# Signed installation, Kimi and loopback-only Messages. No host mounts or API keys.
set -euo pipefail
cd "$(dirname "$0")/../.."
clients=$(cd "$1" && pwd -P)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
source evals/portability/linux123.sh
export COPYFILE_DISABLE=1
bash evals/portability/update123-linux.sh --build-clients "$tmp/binaries.tar"
tar --no-xattrs -cf - .claude-plugin scripts/render-antigravity-agents.sh adapters/antigravity/plugin.json agents docs skills schemas \
  evals/portability/{test_kimi123,test_update123,clients123,stage123,seal123,hosts122,prepare122,build}.py \
  -C "$tmp" binaries.tar -C "$clients" kimi node package |
docker run --rm --pull=never --network none --platform "linux/$arch" --cap-drop ALL \
  --security-opt no-new-privileges -i --user 10001:10001 "$runner" sh -ec '
    cd /tmp
    tar --no-same-owner -xf -
    tar --no-same-owner -xf binaries.tar
    uname -sm
    sha256sum node package/dist/main.mjs engine-rs/target/release/deliver-engine updater-rs/target/release/deliver-update
    export PATH="/tmp/signing:$PATH" LD_LIBRARY_PATH=/tmp/signing TMPDIR=/var/tmp
    export PREVIOUS_ENGINE=/tmp/engine-rs/target/debug/deliver-engine
    export KIMI_TEST_CONTAINER=1 KIMI_TEST_CLI=/tmp/kimi
    node_version=$(./node --version)
    echo "$node_version"
    HOME=/var/tmp ./kimi --version
    python3 -IB evals/portability/test_kimi123.py -v
  '
