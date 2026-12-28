"""Build-machine preparation. The test target only receives the resulting files."""
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import build

OLD = "69f182b8fca43fa93b1e5886800216c4c74b598e"
HERE = Path(__file__).resolve().parent


def previous(output):
    source = subprocess.check_output(["git", "archive", OLD, ".claude-plugin", "adapters", "agents",
                                      "bin", "docs", "hooks", "lib", "schemas", "scripts", "skills"],
                                     cwd=HERE.parents[1])
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        build.unpack(io.BytesIO(source), root)
        # Match the #121 wrapper insertion points in the older sources.
        build.replace(root / "bin/merge-review-reports.sh", 'python3 - "$output"', 'exec python3 -IB - "$output"')
        build.replace(root / "lib/deliver_engine/diagnostics.py", '    checks["python_version"]',
                      '    details = {}\n    checks["python_version"]')
        build.replace(root / "lib/deliver_engine/diagnostics.py", 'else "unknown_forge")',
                      'else "unknown_forge", **details)')
        build.adapt(root)
        build.pack(root, output)


def prepare(target, dest):
    name = {"intel": "macos-x86_64", "mac": "macos-arm64", "arm64": "linux-arm64", "amd64": "linux-x86_64"}[target]
    triple = {"intel": "x86_64-apple-darwin", "mac": "aarch64-apple-darwin", "arm64": "aarch64-unknown-linux-gnu",
              "amd64": "x86_64-unknown-linux-gnu"}[target]
    results = HERE.parent / "results"
    intel = json.loads((HERE / "intel122.json").read_text()) if target == "intel" else None
    for src, filename, digest in (
        (results / "121" / f"deliver-{triple}.tar.gz", "current.tar.gz",
         intel["121"]["sha256"] if intel else json.loads((HERE / "results121.json").read_text())[triple]["sha256"]),
        (results / "106" / f"deliver-read-{name}", "reader",
         intel["106"]["sha256"] if intel else json.loads((HERE.parent / "rust/results106.json").read_text())["targets"][name]["sha256"]),
    ):
        if hashlib.sha256(src.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Unexpected digest for {src}")
        shutil.copy(src, dest / filename)
    previous(dest / "previous.tar.gz")
    shutil.copy(HERE / "lifecycle.sh", dest)


if __name__ == "__main__":
    prepare(sys.argv[1], Path(sys.argv[2]))
