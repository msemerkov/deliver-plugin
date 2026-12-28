#!/usr/bin/env bash
# Input is a directory of verified Linux clients for this architecture.
set -euo pipefail
cd "$(dirname "$0")/../.."
clients=$(cd "$1" && pwd -P)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
source evals/portability/linux123.sh
export COPYFILE_DISABLE=1
bash evals/portability/update123-linux.sh --build-clients "$tmp/binaries.tar"
tar --no-xattrs -cf - .claude-plugin scripts/render-antigravity-agents.sh adapters/antigravity/plugin.json agents docs skills schemas \
  evals/portability/{mentions123,clients123,signed123,stage123,seal123,hosts122,prepare122,build}.py \
  -C "$tmp" binaries.tar -C "$clients" claude kimi codex agy node package |
docker run --rm --pull=never --network none --platform "linux/$arch" --cap-drop ALL \
  --security-opt no-new-privileges -i --user 10001:10001 "$runner" sh -ec '
    cd /tmp
    tar --no-same-owner -xf -
    tar --no-same-owner -xf binaries.tar
    sha256sum claude codex kimi agy
    export TMPDIR=/var/tmp
    PATH="/tmp:/tmp/signing:$PATH" LD_LIBRARY_PATH=/tmp/signing python3 -IB evals/portability/clients123.py \
      --signed --previous /tmp/engine-rs/target/debug/deliver-engine --codex /tmp/codex --kimi /tmp/kimi
    python3 -IB evals/portability/mentions123.py
  '
