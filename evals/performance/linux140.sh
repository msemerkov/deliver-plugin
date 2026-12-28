#!/bin/sh
# Native arm64 only. No pulls, external network, host mounts or inherited credentials.
set -eu
umask 077
action=${1:-smoke}
case "$action:$#" in
  smoke:0|smoke:1) ;;
  run:2) mkdir -p "$2"; out="$(cd "$2" && pwd)/linux-aarch64.jsonl"
         if [ -e "$out" ] || [ -L "$out" ]; then echo "already exists: $out" >&2; exit 1; fi ;;
  *) echo 'usage: sh evals/performance/linux140.sh [smoke | run RAW_DIR]' >&2; exit 2 ;;
esac
test "$(uname -m)" = arm64 || { echo 'native arm64 Mac required' >&2; exit 1; }
cd "$(dirname "$0")/../.."
DELIVER_LINUX_ARCH=arm64
. ./evals/portability/linux123.sh
container() {
    docker run --rm --pull=never --network none --platform linux/arm64 \
        --cap-drop ALL --security-opt no-new-privileges --user 10001:10001 \
        --env HOME=/tmp --env CARGO_HOME=/tmp/cargo -i "$@"
}
test "$(docker info --format '{{.Architecture}}')" = aarch64 || {
    echo 'native Linux aarch64 Docker server required' >&2; exit 1;
}
export COPYFILE_DISABLE=1
work=$(mktemp -d)
work=$(cd "$work" && pwd)
trap 'rm -rf "$work"' EXIT
base=1acf0634ab7de64c9173be8842132e6105ee9f41
candidate=$(git --no-replace-objects rev-parse --verify 'HEAD^{commit}')
bench=evals/performance/bench140
for commit in "$base" "$candidate"; do
    mkdir "$work/$commit"
    git --no-replace-objects archive "$commit" -- engine-rs/src engine-rs/Cargo.toml \
        engine-rs/Cargo.lock skills schemas >"$work/src.tar"
    tar -xf "$work/src.tar" -C "$work/$commit"
done
git --no-replace-objects archive "$candidate" -- "$bench" engine-rs/tests/common/sandbox.rs >"$work/tests.tar"
tar -xf "$work/tests.tar" -C "$work/$candidate"
# Only smoke can exercise local edits before the benchmark itself is committed.
if [ "$action" = smoke ]; then
    for f in Cargo.toml Cargo.lock build.rs src/main.rs src/report.rs src/fixture.rs; do
        cp "$bench/$f" "$work/$candidate/$bench/$f"
    done
fi
cd "$work"
cargo vendor --locked --offline --quiet --manifest-path "$base/engine-rs/Cargo.toml" \
    --sync "$candidate/engine-rs/Cargo.toml" --sync "$candidate/$bench/Cargo.toml" vendor >/dev/null
tar --no-xattrs -cf inputs.tar "$base" "$candidate" vendor
container "$builder" sh -ec '
    cd /tmp
    tar --no-same-owner -xf -
    mkdir .cargo
    printf "%s\n" "[source.crates-io]" "replace-with = \"offline\"" "[source.offline]" "directory = \"vendor\"" >.cargo/config.toml
    for crate in "$1/engine-rs" "$2/engine-rs" "$2/$3"; do
        cargo build --manifest-path "$crate/Cargo.toml" --locked --offline --no-default-features --release >&2
    done
    for sha in "$1" "$2"; do
        mkdir "$sha/bin"
        cp "$sha/engine-rs/target/release/deliver-engine" "$sha/bin/"
    done
    cp "$2/$3/target/release/bench140" .
    tar -cf - bench140 "$1/bin" "$1/skills" "$1/schemas" "$2/bin" "$2/skills" "$2/schemas"
' _ "$base" "$candidate" "$bench" <inputs.tar >runner.tar
run_bench() {
    container "$runner" sh -ec '
        cd /tmp
        tar --no-same-owner -xf -
        set -- "$1" "$2" "$3" "$PWD/$1/bin/deliver-engine" "$PWD/$2/bin/deliver-engine"
        ./bench140 smoke "$4" "$5"
        if [ "$3" = run ]; then
            status=0
            ./bench140 run "$4" "$5" "$2" raw || status=$?
            if test -f raw/linux-aarch64.jsonl; then cat raw/linux-aarch64.jsonl; fi
            exit "$status"
        fi
    ' _ "$base" "$candidate" "$action" <runner.tar
}
if [ "$action" = run ]; then
    set -C
    run_bench >"$out"
else
    run_bench
fi
