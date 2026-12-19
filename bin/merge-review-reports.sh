#!/usr/bin/env bash
# Merge and deduplicate 2+ deliver JSON review reports into a unified report.
# Usage: merge-review-reports.sh <output.json> <in1.json> [<in2.json> ...]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ $# -lt 2 ]; then
  echo "Usage: merge-review-reports.sh <output.json> <in1.json> [<in2.json> ...]" >&2
  exit 1
fi

output="$1"
shift

for in_file in "$@"; do
  bash "$SCRIPT_DIR/validate-review-json.sh" "$in_file"
done

python3 - "$output" "$@" <<'PYEOF'
from __future__ import annotations

import datetime
import json
import os
import re
import sys

SEV_RANK = {"BLOCKER": 3, "MAJOR": 2, "MINOR": 1}
CONF_RANK = {"CONFIRMED": 2, "PLAUSIBLE": 1, None: 0}


def parse_location(loc: str) -> tuple[str, int | None, str]:
    norm = loc.strip()
    while norm.startswith("./"):
        norm = norm[2:]
    m = re.match(r"^(.*?):(\d+)(?::\d+|-\d+(?::\d+)?)?$", norm)
    if m:
        return m.group(1), int(m.group(2)), norm
    return norm, None, norm


def paths_match(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    if a.startswith("/") and not b.startswith("/"):
        return a.endswith("/" + b)
    if b.startswith("/") and not a.startswith("/"):
        return b.endswith("/" + a)
    return False


def summary_tokens(text: str) -> list[str]:
    # Keep Unicode words, short identifiers, negations and operators in order.
    return re.findall(r"\w+|[^\w\s]", text.strip().rstrip(".").casefold())


def is_duplicate(a: dict, b: dict) -> bool:
    path_a, line_a, loc_a = parse_location(a.get("location", ""))
    path_b, line_b, loc_b = parse_location(b.get("location", ""))
    if not paths_match(path_a, path_b):
        return False

    line_close = (loc_a == loc_b) or (
        line_a is not None and line_b is not None and abs(line_a - line_b) <= 3
    )
    if not line_close:
        return False

    if a.get("owner") != b.get("owner"):
        return False

    # Shared rule labels are not evidence of duplicate findings. Allow only
    # a single trailing qualifier after a substantial matching description.
    short, long = sorted((summary_tokens(a["summary"]), summary_tokens(b["summary"])), key=len)
    if not any(token.isalnum() for token in short):
        return False
    return short == long or (
        len(long) == len(short) + 1 and long[:-1] == short
        and sum(token.isalnum() for token in short) >= 4
        and long[-1].isalpha()
    )


def issue_priority(item: dict) -> tuple[int, int]:
    return (
        SEV_RANK.get(item.get("severity", "MINOR"), 0),
        CONF_RANK.get(item.get("confidence"), 0),
    )


def merge_pair(primary: dict, incoming: dict) -> dict:
    winner, other = (
        (primary, incoming)
        if issue_priority(primary) >= issue_priority(incoming)
        else (incoming, primary)
    )
    merged = dict(winner)
    sources = []
    for candidate in (primary, incoming):
        for s in candidate.get("sources") or [candidate.get("source", "")]:
            if s and s not in sources:
                sources.append(s)
    merged["sources"] = sources
    merged["source"] = "+".join(sources) if len(sources) > 1 else sources[0]
    if not merged.get("fix") and other.get("fix"):
        merged["fix"] = other["fix"]
    return merged


output_path = sys.argv[1]
input_paths = sys.argv[2:]

merged_from = []
diff_base = None
positive_notes = []
seen_notes = set()
merged_issues = []

for path in input_paths:
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)

    rev = data.get("reviewer") or path
    if rev not in merged_from:
        merged_from.append(rev)
    if "diff_base" in data:
        if diff_base is None:
            diff_base = data["diff_base"]
            base_path = path
        elif diff_base != data["diff_base"]:
            sys.exit(
                f"Conflicting diff_base: {base_path} ({diff_base!r}) "
                f"and {path} ({data['diff_base']!r})"
            )

    for note in data.get("positive_notes") or []:
        if isinstance(note, str) and note and note not in seen_notes:
            seen_notes.add(note)
            positive_notes.append(note)

    for raw in data.get("issues") or []:
        item = dict(raw)
        src = item.get("source") or rev
        item["source"] = src
        item["sources"] = item.get("sources") or [src]

        matched_idx = None
        for idx, existing in enumerate(merged_issues):
            if is_duplicate(existing, item):
                matched_idx = idx
                break

        if matched_idx is not None:
            merged_issues[matched_idx] = merge_pair(merged_issues[matched_idx], item)
        else:
            merged_issues.append(item)

verdict = (
    "OBJECTIONS"
    if any(i.get("severity") in ("BLOCKER", "MAJOR") for i in merged_issues)
    else "NO_OBJECTIONS"
)

report = {
    "reviewer": "deliver-merged-review",
    "created_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "verdict": verdict,
    "merged_from": merged_from,
    "issues": merged_issues,
    "positive_notes": positive_notes,
}
if diff_base is not None:
    report["diff_base"] = diff_base

out_dir = os.path.dirname(output_path)
if out_dir:
    os.makedirs(out_dir, exist_ok=True)

with open(output_path, "w", encoding="utf-8") as fh:
    json.dump(report, fh, indent=2)
    fh.write("\n")
PYEOF

bash "$SCRIPT_DIR/validate-review-json.sh" "$output"
