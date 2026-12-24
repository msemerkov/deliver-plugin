#!/usr/bin/env bash
# Compatibility entry point for installed plugins and isolated eval fixtures.
set -euo pipefail
exec python3 -IB -c '
from pathlib import Path
import sys
folder = Path(sys.argv[1]).resolve().parent
root = folder.parent if folder.name == "bin" else folder
sys.path.insert(0, str(root / "lib"))
from deliver_engine.review_merge_cli import main
sys.exit(main(folder, sys.argv[2:]))
' "${BASH_SOURCE[0]}" "$@"
