#!/usr/bin/env bash
# Build offline in a disposable container. Only source and vendored crates enter.
set -euo pipefail
cd "$(dirname "$0")"
arch=${1:?expected arm64 or amd64}
case "$arch" in
  arm64) digest=f0e216c245a1044e77982d24fd09991448bcd12648115cd6bf2ce1c3d63633a9 ;;
  amd64) digest=c6d2b4f8115be78af2a07072f61cffbbb4d6c93b55a4712b922fb7391db6a2bc ;;
  *) exit 2 ;;
esac
deps=${2:?directory containing vendor from cargo vendor}
dest=${3:?new output file}
test ! -e "$dest"
compiler=rust:1.87-slim-bookworm@sha256:$digest
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
COPYFILE_DISABLE=1 tar -cf - src Cargo.toml Cargo.lock -C "$deps" vendor |
  docker run --rm --platform "linux/$arch" --network none -i "$compiler" sh -ec '
    cd /tmp
    tar -xf -
    mkdir .cargo
    printf "%s\n" "[source.crates-io]" "replace-with = \"offline\"" "[source.offline]" "directory = \"vendor\"" >.cargo/config.toml
    cargo test --locked --offline >&2
    cargo build --locked --offline --release >&2
    cat target/release/deliver-read
  ' > "$tmp/deliver-read"
test -s "$tmp/deliver-read"
chmod +x "$tmp/deliver-read"
cp "$tmp/deliver-read" "$dest"
