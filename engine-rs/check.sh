#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
cargo fmt --check
cargo build --features legacy-compat --locked
cargo test --features legacy-compat --locked
python3 -IB guidance_table.py --check
python3 -IB contract.py
python3 -IB next_contract.py
python3 -IB read_contract.py
python3 -IB client_contract.py
python3 -IB context_contract.py
python3 -IB intake_contract.py
python3 -IB migration_contract.py
python3 -IB event_contract.py
python3 -IB metrics_contract.py
python3 -IB checks_contract.py
python3 -IB spec_contract.py
python3 -IB ci_contract.py
python3 -IB publish_contract.py
python3 -IB chat_contract.py
python3 -IB hook_contract.py
python3 -IB stop_contract.py
python3 -IB merge_contract.py
python3 -IB admission_contract.py
python3 -IB recovery_contract.py
python3 -IB operator_contract.py
python3 -IB maintenance_contract.py
python3 -IB alerts_contract.py
reader="$PWD/target/debug/deliver-engine"
bash ../evals/rust/smoke.sh "$reader" ../tests/engine/fixture-v2-270.json
bash ../evals/rust/check.sh "$reader" --full-next --with-resume --with-sync-chat
