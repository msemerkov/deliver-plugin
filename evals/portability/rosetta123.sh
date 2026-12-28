#!/usr/bin/env bash
# Intel target on an Apple Silicon test host. No writes to the arm64 build tree.
set -euo pipefail
cd "$(dirname "$0")/../.."
[[ $(uname -sm) == 'Darwin arm64' ]]
target=x86_64-apple-darwin
py=$(command -v python3)
arch -x86_64 "$py" -IB -c 'import platform,sys; assert platform.machine()=="x86_64" and sys.version_info >= (3,10)'
gitdir=$(dirname "$(xcrun --find git)")
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export COPYFILE_DISABLE=1
git archive 72239d5831256c8a9e9bacc83c49cdbfcff894c4 | tar -xf - -C "$tmp"
tar --no-xattrs -cf - {engine-rs,updater-rs}/{src,Cargo.toml,Cargo.lock} \
    engine-rs/*.py engine-rs/check.sh evals/rust/{compare.py,smoke.sh,src/steps.json} \
    evals/portability/{*.py,probe123.rs} | tar -xf - -C "$tmp"
cd "$tmp"
for crate in updater-rs engine-rs; do
    cargo build --manifest-path "$crate/Cargo.toml" --locked --offline --release --target "$target"
    mkdir -p "$crate/target/release"
    cp "$crate/target/$target/release/"deliver-* "$crate/target/release/"
done
rustc --target "$target" --edition 2021 evals/portability/probe123.rs -o suite
cd engine-rs
cargo test --locked --offline --target "$target"
CARGO_PROFILE_DEV_DEBUG=0 cargo build --locked --offline --target "$target"
cp "target/$target/debug/deliver-engine" ../previous
cargo test --features legacy-compat --locked --offline --target "$target"
cargo build --features legacy-compat --locked --offline --target "$target"
cp "target/$target/debug/deliver-engine" target/debug/
test_exe=$(cargo test --features legacy-compat --locked --offline --target "$target" --no-run --message-format=json |
    "$py" -IB -c 'import json,sys; print(next(r["executable"] for r in map(json.loads,sys.stdin) if r.get("executable") and r["profile"]["test"]))')
cp "$test_exe" target/debug/crash-test
cd ..
# Bypass the x86_64 /usr/bin/git shim when only arm64 Command Line Tools are installed.
export PATH="$(dirname "$py"):$gitdir:$PATH" PYTHONDONTWRITEBYTECODE=1
binary="$PWD/engine-rs/target/release/deliver-engine"
file "$binary" updater-rs/target/release/deliver-update
arch -x86_64 "$py" -IB evals/portability/runtime123.py "$binary" suite
DELIVER_TEST_CLI="$binary" arch -x86_64 "$py" -IB -m unittest discover -v -s tests/engine -p test_cli_contract.py
PREVIOUS_ENGINE="$PWD/previous" PROBE123="$PWD/suite" arch -x86_64 "$py" -IB evals/portability/test_update123.py
PREVIOUS_ENGINE="$PWD/previous" PROBE123="$PWD/suite" arch -x86_64 "$py" -IB evals/portability/test_restore123.py
if [[ $# -gt 0 ]]; then
    SDKROOT="$(xcrun --show-sdk-path)" arch -x86_64 "$py" -IB evals/portability/clients123.py --signed --previous "$PWD/previous" "$@"
fi
cd engine-rs
export RUST_TEST_EXE="$PWD/target/debug/crash-test"
"$py" -IB guidance_table.py --check
for suite in $(awk '/^python3 -IB .*contract.py$/ {print $3}' check.sh); do
    "$py" -IB "$suite"
done
reader="$PWD/target/debug/deliver-engine"
bash ../evals/rust/smoke.sh "$reader" ../tests/engine/fixture-v2-270.json
"$py" -IB ../evals/rust/compare.py "$(cd ..; pwd -P)" "$reader" --full-next --with-resume --with-sync-chat
