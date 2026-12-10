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


def tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9_]{3,}", text.lower())}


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

    sum_a = a.get("summary", "").strip().lower()
    sum_b = b.get("summary", "").strip().lower()
    if sum_a == sum_b:
        return True

    if a.get("owner") != b.get("owner"):
        return False

    tok_a = tokens(f"{a.get('rule', '')} {a.get('summary', '')}")
    tok_b = tokens(f"{b.get('rule', '')} {b.get('summary', '')}")
    if not tok_a or not tok_b:
        return False
    jaccard = len(tok_a & tok_b) / len(tok_a | tok_b)
    return jaccard >= 0.35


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
    if diff_base is None and data.get("diff_base"):
        diff_base = data["diff_base"]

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
if diff_base:
    report["diff_base"] = diff_base

out_dir = os.path.dirname(output_path)
if out_dir:
    os.makedirs(out_dir, exist_ok=True)

with open(output_path, "w", encoding="utf-8") as fh:
    json.dump(report, fh, indent=2)
    fh.write("\n")
PYEOF

bash "$SCRIPT_DIR/validate-review-json.sh" "$output"
