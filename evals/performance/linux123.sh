#!/usr/bin/env bash
# Offline local images, no checkout volumes. Run after the macOS series.
set -euo pipefail
cd "$(dirname "$0")/../.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export COPYFILE_DISABLE=1
source evals/portability/linux123.sh
run=(docker run --rm --pull=never --network none --platform "linux/$arch"
    --cap-drop ALL --security-opt no-new-privileges -i)
cargo vendor --locked --offline --quiet --manifest-path engine-rs/Cargo.toml \
    --sync updater-rs/Cargo.toml "$tmp/vendor" >/dev/null
tar --no-xattrs -cf - {engine-rs,updater-rs}/{src,Cargo.toml,Cargo.lock} -C "$tmp" vendor |
  "${run[@]}" "$builder" sh -ec '
    cd /tmp
    tar --no-same-owner -xf -
    mkdir .cargo
    printf "%s\n" "[source.crates-io]" "replace-with = \"offline\"" "[source.offline]" "directory = \"vendor\"" >.cargo/config.toml
    for crate in engine-rs updater-rs; do
      cargo build --release --no-default-features --locked --offline --manifest-path "$crate/Cargo.toml" >&2
    done
    tar -cf - -C /tmp/engine-rs/target/release deliver-engine -C /tmp/updater-rs/target/release deliver-update
  ' >"$tmp/bin.tar"
git archive 72239d5831256c8a9e9bacc83c49cdbfcff894c4 bin lib skills agents schemas hooks docs .claude-plugin tests/engine evals/fixtures > "$tmp/reference.tar"
tar --no-xattrs -cf - evals/performance/{*.py,measure123.sh} evals/portability/{stage123,seal123}.py \
  evals/rust/{compare.py,src/steps.json} engine-rs/junit_script.py .claude-plugin scripts/render-antigravity-agents.sh \
  adapters/antigravity/plugin.json skills agents schemas docs -C "$tmp" reference.tar bin.tar |
  "${run[@]}" "$runner" sh -ec '
    cd /tmp
    export HOME=/tmp LANG=C.UTF-8
    tar --no-same-owner -xf -
    mkdir -p run/baseline
    tar --no-same-owner -xf reference.tar -C run/baseline
    tar --no-same-owner -xf bin.tar -C run
    bash evals/performance/measure123.sh "$PWD/run" "$@"
  ' _ "$@"
