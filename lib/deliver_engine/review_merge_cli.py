"""Filesystem and command-line adapter for the portable report merger."""
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys

from .review_merge import merge
from .review_schema import read_report


def main(folder, args):
    if len(args) < 2:
        print("Usage: merge-review-reports.sh <output.json> <in1.json> [<in2.json> ...]", file=sys.stderr)
        return 1
    reports = []
    for name in args[1:]:
        try:
            doc = read_report(Path(name))
        except (OSError, ValueError):
            # Preserve the portable validator's exact jq diagnostics on invalid
            # input. A second read must never authorize a rejected document.
            result = subprocess.run(["bash", folder / "validate-review-json.sh", name])
            if not result.returncode:
                print("missing_or_invalid_report:" + name, file=sys.stderr)
            return 1
        reports.append((name, doc))
    try:
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        report = merge(reports, stamp)
        path = Path(args[0])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0
