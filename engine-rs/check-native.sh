#!/usr/bin/env bash
# Build the actual package candidate without the legacy compatibility feature.
set -euo pipefail
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cargo test --manifest-path engine-rs/Cargo.toml --locked --no-default-features \
  -- --format pretty --color never | tee "$tmp/results"
rustc --edition 2021 --test engine-rs/tools/coverage.rs -o "$tmp/check-coverage"
"$tmp/check-coverage"
rustc --edition 2021 engine-rs/tools/coverage.rs -o "$tmp/coverage"
"$tmp/coverage" < "$tmp/results"
cargo build --manifest-path engine-rs/Cargo.toml --release --locked
rustc --edition 2021 evals/portability/probe123.rs -o "$tmp/suite"
binary="$PWD/engine-rs/target/release/deliver-engine"
python3 -IB evals/portability/runtime123.py "$binary" "$tmp/suite"
python3 -IB evals/portability/positive123.py "$binary" "$tmp/suite" Positive
DELIVER_TEST_CLI="$binary" python3 -IB -m unittest discover -v -s tests/engine -p test_cli_contract.py
