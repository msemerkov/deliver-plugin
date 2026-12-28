#!/usr/bin/env bash
# Inputs from fetch-clients123.py and update123-linux.sh --build-clients.
set -euo pipefail
cd "$(dirname "$0")/../../.."
export COPYFILE_DISABLE=1
tar --no-xattrs -cf - engine-rs/*.py tests/engine/*.py lib/deliver_engine/*.py schemas \
  evals/portability/*.py evals/reliability/readiness97/*.py -C "$1" codex binaries.tar |
docker run --rm --pull=never --network none --platform linux/arm64 --cap-drop ALL \
  --security-opt no-new-privileges -i --user 65534:65534 \
  --tmpfs /nonexistent:mode=0700,uid=65534,gid=65534 deliver-107:arm64 sh -ec '
    cd /tmp
    tar --no-same-owner -xf -
    tar --no-same-owner -xf binaries.tar
    HOME=/tmp python3 -IB evals/reliability/readiness97/receipts97.py
  '
