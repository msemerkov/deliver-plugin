#!/usr/bin/env bash
# Build the release executable and a native project check. No network or host mounts.
set -euo pipefail
cd "$(dirname "$0")/../.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export COPYFILE_DISABLE=1
cargo vendor --locked --offline --quiet --manifest-path engine-rs/Cargo.toml "$tmp/vendor" >/dev/null
source evals/portability/linux123.sh
run=(docker run --rm --pull=never --network none --platform "linux/$arch"
     --cap-drop ALL --security-opt no-new-privileges -i)
tar --no-xattrs -cf - -C engine-rs src Cargo.toml Cargo.lock -C ../evals/portability probe123.rs -C "$tmp" vendor |
  "${run[@]}" "$builder" sh -ec '
    cd /tmp
    tar --no-same-owner -xf -
    mkdir .cargo
    printf "%s\n" "[source.crates-io]" "replace-with = \"offline\"" "[source.offline]" "directory = \"vendor\"" >.cargo/config.toml
    cargo build --offline --locked --release >&2
    rustc --edition 2021 probe123.rs -o suite
    tar -cf - suite target/release/deliver-engine
  ' >"$tmp/binaries.tar"
git archive 72239d5831256c8a9e9bacc83c49cdbfcff894c4 \
  bin lib hooks .claude-plugin scripts/render-antigravity-agents.sh adapters/antigravity/plugin.json agents docs skills schemas tests/engine evals/fixtures/specs >"$tmp/reference.tar"
tar --no-xattrs -cf - engine-rs/*.py evals/portability/{runtime123,stage123,positive123}.py -C "$tmp" binaries.tar reference.tar |
  "${run[@]}" --user 65534:65534 --tmpfs /nonexistent:mode=0700,uid=65534,gid=65534 "$runner" sh -ec '
    cd /tmp
    tar --no-same-owner -xf -
    tar --no-same-owner -xf binaries.tar
    tar --no-same-owner -xf reference.tar
    python3 -IB evals/portability/positive123.py target/release/deliver-engine suite
    ldd target/release/deliver-engine
    python3 -IB evals/portability/runtime123.py target/release/deliver-engine suite
    DELIVER_TEST_CLI="$PWD/target/release/deliver-engine" python3 -IB -m unittest discover -v -s tests/engine -p test_cli_contract.py
  '
