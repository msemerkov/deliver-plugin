#!/usr/bin/env bash
# No network or host mounts. Signing keys are generated inside the disposable test container.
set -euo pipefail
cd "$(dirname "$0")/../.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export COPYFILE_DISABLE=1
cargo vendor --manifest-path engine-rs/Cargo.toml --sync updater-rs/Cargo.toml --locked --offline --quiet "$tmp/vendor" >/dev/null
source evals/portability/linux123.sh
run=(docker run --rm --pull=never --network none --platform "linux/$arch"
     --cap-drop ALL --security-opt no-new-privileges -i)
tar --no-xattrs -cf - {engine-rs,updater-rs}/{src,Cargo.toml,Cargo.lock} evals/portability/probe123.rs -C "$tmp" vendor |
  "${run[@]}" "$builder" sh -ec '
    cd /tmp
    tar --no-same-owner -xf -
    mkdir .cargo
    printf "%s\n" "[source.crates-io]" "replace-with = \"offline\"" "[source.offline]" "directory = \"vendor\"" >.cargo/config.toml
    cargo build --manifest-path updater-rs/Cargo.toml --offline --locked --no-default-features --release >&2
    cargo build --manifest-path engine-rs/Cargo.toml --offline --locked --no-default-features --release >&2
    CARGO_PROFILE_DEV_DEBUG=0 cargo build --manifest-path engine-rs/Cargo.toml --offline --locked >&2
    rustc --edition 2021 evals/portability/probe123.rs -o suite
    mkdir signing
    cp /usr/bin/openssl /usr/lib/$(gcc -dumpmachine)/libcrypto.so.3 /usr/lib/$(gcc -dumpmachine)/libssl.so.3 signing/
    tar -cf - signing suite engine-rs/target/debug/deliver-engine engine-rs/target/release/deliver-engine updater-rs/target/release/deliver-update
  ' >"$tmp/binaries.tar"
if [[ "${1:-}" == --build-clients ]]; then
  (set -C; cat "$tmp/binaries.tar" > "$2")
  exit
fi
if [[ "${1:-}" == --minimal ]]; then
  tar --no-xattrs -cf - .claude-plugin scripts/render-antigravity-agents.sh adapters/antigravity/plugin.json agents docs skills schemas evals/portability/{minimal123.sh,stage123.py,seal123.py} -C "$tmp" binaries.tar |
    "${run[@]}" "$runner" sh -ec '
      cd /tmp
      tar --no-same-owner -xf -
      tar --no-same-owner -xf binaries.tar
      export PATH="/tmp/signing:$PATH" LD_LIBRARY_PATH=/tmp/signing
      openssl genpkey -algorithm ED25519 -out secret
      openssl pkey -in secret -pubout -outform DER -out public.der
      openssl genpkey -algorithm ED25519 -out rescue
      openssl pkey -in rescue -pubout -outform DER -out rescue.der
      builder=evals/portability/seal123.py
      python3 -IB "$builder" bootstrap updater-rs/target/release/deliver-update public.der rescue.der 1 bootstrap.kit >record
      python3 -IB -c "import json; print(json.load(open(\"record\"))[\"kit_sha256\"])" >&2
      python3 -IB "$builder" pack engine-rs/target/debug/deliver-engine 1 first
      python3 -IB "$builder" pack engine-rs/target/release/deliver-engine 2 second
      python3 -IB "$builder" sign first secret one.bundle
      python3 -IB "$builder" sign second secret two.bundle
      sha256sum bootstrap.kit one.bundle two.bundle >&2
      (cd updater-rs/target/release && sha256sum deliver-update) >&2
      tar -cf - bootstrap.kit one.bundle two.bundle suite evals/portability/minimal123.sh -C updater-rs/target/release deliver-update
    ' >"$tmp/kit.tar" 2>"$tmp/pin" || { cat "$tmp/pin" >&2; exit 1; }
  # Supply the checker from the trusted runner image, outside the test kit.
  "${run[@]}" "$runner" sh -ec 'cd /usr/bin && tar -cf - sha256sum' >"$tmp/checker.tar"
  tail -5 "$tmp/pin" >"$tmp/record"
  cat "$tmp/checker.tar" "$tmp/kit.tar" |
  "${run[@]}" --env "KIT_PIN=$(head -1 "$tmp/record")" --env "MEDIA_HASHES=$(tail -4 "$tmp/record")" --read-only --tmpfs /tmp:exec,mode=1777 "deliver-122:$arch" sh -ec 'cd /tmp && tar -ixf - && bash evals/portability/minimal123.sh'
  exit
fi
tar --no-xattrs -cf - .claude-plugin scripts/render-antigravity-agents.sh adapters/antigravity/plugin.json agents docs skills schemas     evals/portability/{clients123,stage123,seal123,test_update123,test_restore123,hosts122,prepare122,build}.py -C "$tmp" binaries.tar |
  "${run[@]}" "$runner" sh -ec '
    cd /tmp
    tar --no-same-owner -xf -
    tar --no-same-owner -xf binaries.tar
    export PATH="/tmp/signing:$PATH" LD_LIBRARY_PATH=/tmp/signing PROBE123=/tmp/suite PREVIOUS_ENGINE=/tmp/engine-rs/target/debug/deliver-engine
    python3 -IB evals/portability/test_update123.py
    python3 -IB evals/portability/test_restore123.py
  '
