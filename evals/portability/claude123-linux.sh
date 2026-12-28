#!/usr/bin/env bash
# Verified native Claude CLI only. No mounts, external network or host credentials.
set -euo pipefail
cd "$(dirname "$0")/../.."
source evals/portability/linux123.sh
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export COPYFILE_DISABLE=1
run=(docker run --rm --pull=never --network none --platform "linux/$arch"
     --cap-drop ALL --security-opt no-new-privileges -i)
bash evals/portability/update123-linux.sh --build-clients "$tmp/binaries.tar"
"${run[@]}" "$builder" sh -ec 'rustc --edition 2021 - -o /tmp/probe && cat /tmp/probe' \
    <evals/portability/probe_claude123.rs >"$tmp/probe"
chmod 755 "$tmp/probe"
args=(-v)
files=(binaries.tar probe)
if [[ $# == 1 ]]; then
    cp "$1/claude" "$tmp/claude"
    args+=(--real)
    files+=(claude)
fi
tar --no-xattrs -cf - .claude-plugin scripts/render-antigravity-agents.sh adapters/antigravity/plugin.json agents docs skills schemas \
  evals/portability/{test_claude123,test_update123,clients123,stage123,seal123,hosts122,prepare122,build,stop122,check_admission122,admission122,claude122}.py \
  -C "$tmp" "${files[@]}" |
"${run[@]}" --user 10001:10001 "$runner" sh -ec '
    cd /tmp
    tar --no-same-owner -xf -
    tar --no-same-owner -xf binaries.tar
    uname -sm
    id -u
    sha256sum updater-rs/target/release/deliver-update
    sha256sum engine-rs/target/release/deliver-engine
    if test -f claude; then sha256sum claude; fi
    export PATH="/tmp:/tmp/signing:$PATH" LD_LIBRARY_PATH=/tmp/signing TMPDIR=/var/tmp CLAUDE_PROBE=/tmp/probe
    python3 -IB evals/portability/test_claude123.py "$@"
  ' _ "${args[@]}"
