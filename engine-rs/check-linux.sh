#!/usr/bin/env bash
# Offline Linux replay with the local #107 test image. No checkout mounts.
set -euo pipefail
cd "$(dirname "$0")/.."
replay=0
case "${1:-}" in
  "") native=0 ;;
  --native-diff) native=1 ;;
  --release) native=1; replay=1 ;;
  *) echo "Usage: check-linux.sh [--native-diff|--release]" >&2; exit 2 ;;
esac
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export COPYFILE_DISABLE=1
cargo vendor --locked --offline --quiet --manifest-path engine-rs/Cargo.toml "$tmp/vendor" >/dev/null
source evals/portability/linux123.sh
run=(docker run --rm --pull=never --network none --platform "linux/$arch"
     --env "RELEASE_CONTRACT=$replay" --env "NATIVE_DIFF=$native" --cap-drop ALL --security-opt no-new-privileges -i)
tar --no-xattrs -cf - engine-rs/src engine-rs/Cargo.toml engine-rs/Cargo.lock \
    engine-rs/tests/{common,reviews,events,fixtures/ci,fixtures/reviews,fixtures/events} \
    engine-rs/tests/{chat,fixtures/chat,publish,fixtures/publish} \
    engine-rs/tests/{intake,migration,metrics,fixtures/metrics,fixtures/intake,fixtures/migration} \
    evals/fixtures/specs/clean-small-feature.md -C "$tmp" vendor |
  "${run[@]}" "$builder" sh -ec '
    cd /tmp
    tar --no-same-owner -xf -
    mv vendor engine-rs/
    cd engine-rs
    mkdir .cargo
    printf "%s\n" "[source.crates-io]" "replace-with = \"offline\"" "[source.offline]" "directory = \"vendor\"" >.cargo/config.toml
    if [ "$NATIVE_DIFF" = 1 ]; then
        cargo test --bin deliver-engine --no-run --release --no-default-features --offline --locked >&2
        profile=release
    else
        cargo test --bin deliver-engine --no-run --features legacy-compat --offline --locked >&2
        profile=debug
    fi
    set -- $(find target/$profile/deps -name "deliver_engine-*" -type f -executable)
    test "$#" = 1
    cp "$1" crash-test
    if [ "$NATIVE_DIFF" = 1 ]; then
        cargo build --release --no-default-features --offline --locked >&2
        cp target/release/deliver-engine deliver-engine
    else
        cargo build --features legacy-compat --offline --locked >&2
        cp target/debug/deliver-engine deliver-engine
    fi
    tar -cf - deliver-engine crash-test
  ' >"$tmp/binaries.tar"
git archive 72239d5831256c8a9e9bacc83c49cdbfcff894c4 bin scripts/statusline.sh lib skills agents schemas hooks docs .claude-plugin tests/engine evals/fixtures evals/reliability/route95/cases.json > "$tmp/reference.tar"
tar --no-xattrs -cf - engine-rs/*.py engine-rs/src/*.json evals/portability/{review_stop,admission122,test_admission122}.py evals/rust/{compare.py,smoke.sh,src/steps.json} -C "$tmp" reference.tar binaries.tar |
  "${run[@]}" "$runner" sh -ec '
    tar --no-same-owner -xf -
    tar -xf reference.tar
    tar -xf binaries.tar
    export HOME=/tmp LANG=C.UTF-8
    mkdir -p engine-rs/target/debug
    reader="$PWD/engine-rs/target/debug/deliver-engine"
    mv deliver-engine "$reader"
    # Native spec transitions require Git, which is absent from the slim builder.
    cp crash-test engine-rs/target/debug/unit-test
    engine-rs/target/debug/unit-test
    python3 -IB engine-rs/guidance_table.py --check
    # Native comparison collects every mismatch, still exits nonzero on any failure.
    failed=0
    suite() {
        python3 -IB "$@" || {
            if [ "$NATIVE_DIFF" != 1 ]; then exit 1; fi
            failed=1
        }
    }
    suite engine-rs/contract.py
    suite engine-rs/next_contract.py
    suite engine-rs/read_contract.py
    suite engine-rs/client_contract.py
    suite engine-rs/context_contract.py
    RUST_TEST_EXE="$PWD/crash-test" suite engine-rs/intake_contract.py
    RUST_TEST_EXE="$PWD/crash-test" suite engine-rs/migration_contract.py
    RUST_TEST_EXE="$PWD/crash-test" suite engine-rs/event_contract.py
    RUST_TEST_EXE="$PWD/crash-test" suite engine-rs/metrics_contract.py
    suite engine-rs/checks_contract.py
    RUST_TEST_EXE="$PWD/crash-test" suite engine-rs/spec_contract.py
    RUST_TEST_EXE="$PWD/crash-test" suite engine-rs/ci_contract.py
    # Both binaries resolve instruction paths from their executable location.
    mv crash-test engine-rs/target/debug/crash-test
    RUST_TEST_EXE="$PWD/engine-rs/target/debug/crash-test" suite engine-rs/publish_contract.py
    RUST_TEST_EXE="$PWD/engine-rs/target/debug/crash-test" suite engine-rs/chat_contract.py
    RUST_TEST_EXE="$PWD/engine-rs/target/debug/crash-test" suite engine-rs/hook_contract.py
    suite engine-rs/stop_contract.py
    suite engine-rs/merge_contract.py
    suite engine-rs/admission_contract.py
    suite engine-rs/recovery_contract.py
    suite engine-rs/operator_contract.py
    suite engine-rs/maintenance_contract.py
    suite engine-rs/alerts_contract.py
    bash evals/rust/smoke.sh "$reader" tests/engine/fixture-v2-270.json
    suite evals/rust/compare.py "$PWD" "$reader" --full-next --with-resume --with-sync-chat
    exit "$failed"
  '
