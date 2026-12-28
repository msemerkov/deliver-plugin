#!/usr/bin/env bash
# Called in the checkout (macOS) or the disposable runner (Linux).
set -euo pipefail
tmp=$1
shift
binary="$tmp/deliver-engine"
rust="$tmp/package/plugin/bin/deliver-engine"
ref="$tmp/baseline"
unset DELIVER_TEST_CLI
export PYTHONDONTWRITEBYTECODE=1
python3 -IB evals/portability/stage123.py "$binary" "$tmp/package" >/dev/null
cmp "$binary" "$rust"
{
    uname -sm
    if [[ $(uname) == Linux ]]; then ldd "$rust"; else otool -L "$rust" | tail -n +2; fi
    python3 -IB evals/portability/seal123.py pack "$binary" 1 "$tmp/payload"
    python3 -IB - "$tmp" <<'PY'
from pathlib import Path
import hashlib, json, sys
tmp=Path(sys.argv[1])
sizes={}
for name in ("deliver-engine","deliver-update","payload"):
    data=(tmp/name).read_bytes()
    sizes[name]=dict(bytes=len(data),sha256=hashlib.sha256(data).hexdigest())
sizes["installed_bytes"]=sum(p.stat().st_size for p in (tmp/"package").rglob("*")
                             if p.is_file() and not p.is_symlink())
print(json.dumps(sizes))
PY
    python3 -B -m unittest discover -s "$ref/tests/engine" -p test_cli_contract.py
    DELIVER_TEST_CLI="$rust" python3 -B -m unittest discover -s "$ref/tests/engine" -p test_cli_contract.py
    python3 -IB evals/rust/compare.py "$ref" "$rust" --full-next --with-resume --with-sync-chat
} >&2
python3 -BS evals/performance/operations123.py "$tmp" "$@"
