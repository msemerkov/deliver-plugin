#!/usr/bin/env bash
# Replay against a pinned oracle. Never overwrite the developer's debug binary.
set -euo pipefail
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
case "${1:---release}" in
    --release) export RELEASE_CONTRACT=1 ;;
    --native-diff) export RELEASE_CONTRACT=0 ;;
    *) echo "Usage: check-release.sh [--release|--native-diff]" >&2; exit 2 ;;
esac
manifest=engine-rs/Cargo.toml
cargo build --manifest-path "$manifest" --release --no-default-features --locked
cargo test --manifest-path "$manifest" --release --no-default-features --locked
helper=$(cargo test --manifest-path "$manifest" --release --no-default-features --locked --bin deliver-engine --no-run --message-format=json |
    python3 -IB -c 'import json,sys; print(next(r["executable"] for r in map(json.loads,sys.stdin) if r.get("executable") and r["profile"]["test"]))')
git archive 72239d5831256c8a9e9bacc83c49cdbfcff894c4 | tar -xf - -C "$tmp"
mkdir -p "$tmp/engine-rs/target/debug" "$tmp/evals/portability" "$tmp/evals/rust/src"
cp engine-rs/*.py "$tmp/engine-rs/"
cp -R engine-rs/src "$tmp/engine-rs/"
cp evals/portability/{review_stop,admission122,test_admission122}.py "$tmp/evals/portability/"
cp evals/rust/{compare.py,smoke.sh} "$tmp/evals/rust/"
cp evals/rust/src/steps.json "$tmp/evals/rust/src/"
cp engine-rs/target/release/deliver-engine "$tmp/engine-rs/target/debug/"
cp "$helper" "$tmp/engine-rs/target/debug/crash-test"
suites=$(awk '/^python3 -IB .*contract.py$/ {print $3}' engine-rs/check.sh)
cd "$tmp/engine-rs"
export RUST_TEST_EXE="$PWD/target/debug/crash-test" PYTHONDONTWRITEBYTECODE=1
reader="$PWD/target/debug/deliver-engine"
python3 -IB guidance_table.py --check
python3 -IB test_junit_script.py
python3 -IB test_project_release.py
"$reader" doctor | python3 -IB -c 'import json,sys; assert json.load(sys.stdin)["runtime"] == "rust"'
failed=0
for suite in $suites; do
    echo "$suite"
    python3 -IB "$suite" || failed=1
done
bash ../evals/rust/smoke.sh "$reader" ../tests/engine/fixture-v2-270.json
python3 -IB ../evals/rust/compare.py "$(cd ..; pwd -P)" "$reader" --full-next --with-resume --with-sync-chat
exit "$failed"
