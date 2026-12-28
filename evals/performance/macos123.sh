#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
tmp=$(cd "$tmp" && pwd -P)
mkdir "$tmp/baseline"
git archive 72239d5831256c8a9e9bacc83c49cdbfcff894c4 bin lib skills agents schemas hooks docs .claude-plugin tests/engine evals/fixtures | tar -xf - -C "$tmp/baseline"
for crate in engine-rs updater-rs; do
    cargo build --offline --locked --release --no-default-features --manifest-path "$crate/Cargo.toml"
done
cp engine-rs/target/release/deliver-engine updater-rs/target/release/deliver-update "$tmp/"
bash evals/performance/measure123.sh "$tmp" "$@"
