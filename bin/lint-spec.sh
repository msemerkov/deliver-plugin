#!/usr/bin/env bash
# Deterministic zero-token spec linter for deliver Step 4.
# Usage: bin/lint-spec.sh <spec_path> [--mode lightweight|repo-workflow] [--root <worktree_root>] [--out <report.json>]
# Exit 0: NO_OBJECTIONS. Exit 1: OBJECTIONS (BLOCKER/MAJOR present). Exit 2: usage/input error.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ $# -lt 1 ]; then
  echo "Usage: lint-spec.sh <spec_path> [--mode lightweight|repo-workflow] [--root <worktree_root>] [--out <report.json>]" >&2
  exit 2
fi

spec_path="$1"
shift

mode="lightweight"
worktree_root=""
out_path=""

while [ $# -gt 0 ]; do
  case "$1" in
    --mode)
      mode="${2:-}"
      shift 2
      ;;
    --root)
      worktree_root="${2:-}"
      shift 2
      ;;
    --out)
      out_path="${2:-}"
      shift 2
      ;;
    -h|--help)
      echo "Usage: lint-spec.sh <spec_path> [--mode lightweight|repo-workflow] [--root <worktree_root>] [--out <report.json>]"
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

case "$mode" in
  lightweight|repo-workflow)
    ;;
  *)
    echo "Unknown mode: $mode (expected: lightweight, repo-workflow)" >&2
    exit 2
    ;;
esac

if [ ! -f "$spec_path" ]; then
  echo "Missing spec file: $spec_path" >&2
  exit 2
fi

rc=0
python3 - "$spec_path" "$mode" "$worktree_root" "$out_path" <<'PYEOF' || rc=$?
from __future__ import annotations

import datetime
import json
import os
import re
import sys

REQUIRED_HEADINGS = [
    "Goal",
    "Context",
    "Behaviour",
    "Unchanged",
    "Code impact",
    "Non-goals",
    "Decisions",
    "Open questions",
]

TEMPLATE_PLACEHOLDERS = [
    "<task>",
    "<ticket>",
    "<trigger/event>",
    "<state>",
    "<observable outcome>",
    "<unwanted condition>",
    "<existing condition>",
    "<preserved behaviour>",
]

VAGUE_PHRASES_RE = re.compile(
    r"\b(feel fast|feels?\s+(?:slow|fast|awkward)|intuitive|good results|clean and modern|look nice|user[- ]friendly|seamlessly)\b",
    re.IGNORECASE,
)

BULK_OPS_RE = re.compile(
    r"(?:DELETE\s+FROM|UPDATE\s+\S+\s+SET|TRUNCATE\s+|DROP\s+TABLE|\bbulk\s+delete\b|\bbackfill\w*\b)",
    re.IGNORECASE,
)

BULK_SAFEGUARDS_RE = re.compile(
    r"\b(LIMIT|batch\w*|chunk\w*|kill[- ]?switch|feature[- ]?flag|throttl\w*)\b",
    re.IGNORECASE,
)

NEGATED_BEFORE_RE = re.compile(
    r"\b(?:no(?!\s+more\b)|without|neither|nor|not(?!\s+only\b)|never|avoid|skip|omit)\b|n['’]t\b",
    re.I,
)
NEGATED_AFTER_RE = re.compile(
    r"^\s*(?:(?:is|are|was|were|will be|shall be|must be)\s+)?(?:explicitly\s+)?"
    r"(?:not|absent|unsupported|omitted|out of scope)\b",
    re.I,
)

PATH_EXT_RE = re.compile(
    r"\.(?:py|go|ts|tsx|js|jsx|sh|md|json|ya?ml|sql|rs|java|rb|c|h|cc|cpp|hpp|proto|toml)$",
    re.IGNORECASE,
)

SPEC_FILENAMES = {"Makefile", "Dockerfile"}


def parse_sections(text: str) -> tuple[list[str], dict[str, str], str]:
    headings: list[str] = []
    sections: dict[str, list[str]] = {}
    in_scope: list[str] = []
    current: str | None = None
    in_fence = False

    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
        if not in_fence and line.startswith("## "):
            title = line[3:].strip()
            headings.append(title)
            current = title
            sections.setdefault(current, [])
        elif current is not None:
            sections[current].append(line)
        if current is None or current.casefold() != "non-goals":
            in_scope.append(line)

    return headings, {k: "\n".join(v) for k, v in sections.items()}, "\n".join(in_scope)


def has_bulk_safeguard(text: str) -> bool:
    # Keep negation local, including lists such as "without batching or throttling".
    for clause in re.split(r"[.!?;\n]|\bbut\b", text.replace("`", ""), flags=re.I):
        for match in BULK_SAFEGUARDS_RE.finditer(clause):
            if NEGATED_BEFORE_RE.search(clause[:match.start()]):
                break
            if not NEGATED_AFTER_RE.search(clause[match.end():]):
                return True
    return False


def has_concrete_path(section_text: str) -> bool:
    for raw_line in section_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        for token in re.split(r"[\s,()\[\]]+", line):
            tok = token.strip("`'\".:;*")
            if not tok or tok.startswith(("http://", "https://")):
                continue
            if "/" in tok or PATH_EXT_RE.search(tok) or tok in SPEC_FILENAMES:
                return True
    return False


def is_path_like(token: str) -> bool:
    tok = token.strip()
    if not tok or tok.startswith(("http://", "https://")) or " " in tok:
        return False
    return "/" in tok or bool(PATH_EXT_RE.search(tok)) or tok in SPEC_FILENAMES


def main() -> int:
    spec_path, mode, worktree_root, out_path = sys.argv[1:5]
    with open(spec_path, "r", encoding="utf-8") as fh:
        text = fh.read()

    headings, sections, in_scope = parse_sections(text)
    issues: list[dict[str, str]] = []

    def add_issue(severity: str, location: str, rule: str, summary: str, fix: str) -> None:
        issues.append(
            {
                "id": f"LINT-{len(issues) + 1}",
                "severity": severity,
                "owner": "orchestrator",
                "location": location,
                "rule": rule,
                "summary": summary,
                "fix": fix,
                "source": "deliver-spec-linter",
            }
        )

    if mode == "lightweight":
        # 1. Template structure
        missing = [h for h in REQUIRED_HEADINGS if h not in sections]
        if missing:
            add_issue(
                "BLOCKER",
                spec_path,
                "Template structure",
                f"Missing required section(s): {', '.join(missing)}.",
                f"Add the missing ## sections in template order: {', '.join(missing)}.",
            )
        else:
            present_positions = [headings.index(h) for h in REQUIRED_HEADINGS]
            if present_positions != sorted(present_positions):
                add_issue(
                    "MAJOR",
                    spec_path,
                    "Template structure",
                    "Required sections are out of template order.",
                    f"Reorder sections to match: {', '.join(REQUIRED_HEADINGS)}.",
                )

    # 2. Placeholders (both modes)
    found_placeholders: list[str] = []
    lower_text = text.lower()
    for ph in TEMPLATE_PLACEHOLDERS:
        if ph in lower_text:
            found_placeholders.append(ph)
    for m in re.finditer(r"\b(TODO|TBD)\b|\?\?\?", text):
        tok = m.group(0)
        if tok not in found_placeholders:
            found_placeholders.append(tok)
    if found_placeholders:
        add_issue(
            "MAJOR",
            spec_path,
            "No placeholders",
            f"Unresolved placeholder text found: {', '.join(found_placeholders)}.",
            "Replace all template placeholders and TODO/TBD markers with concrete content.",
        )

    if mode == "lightweight":
        # 3. Testable contracts (EARS)
        behaviour_text = sections.get("Behaviour", "")
        unchanged_text = sections.get("Unchanged", "")

        b_entries = []
        for line in behaviour_text.splitlines():
            m = re.match(r"^\s*(?:[-*]\s+)?(B\d+)\b(.*)$", line)
            if m:
                b_entries.append((m.group(1), m.group(2).strip()))

        if "Behaviour" in sections and not b_entries:
            add_issue(
                "MAJOR",
                f"{spec_path}#Behaviour",
                "Testable contracts",
                "Behaviour section has no numbered B* contract entries.",
                "Add at least one numbered observable EARS contract (e.g. - B1 WHEN ... THE SYSTEM SHALL ...).",
            )

        u_entries = []
        for line in unchanged_text.splitlines():
            m = re.match(r"^\s*(?:[-*]\s+)?(U\d+)\b(.*)$", line)
            if m:
                u_entries.append((m.group(1), m.group(2).strip()))

        for cid, body in b_entries + u_entries:
            sec = "Behaviour" if cid.startswith("B") else "Unchanged"
            if VAGUE_PHRASES_RE.search(body):
                add_issue(
                    "MAJOR",
                    f"{spec_path}#{sec}",
                    "Testable contracts",
                    f"Contract {cid} uses subjective/untestable wording: '{body}'.",
                    f"Rewrite {cid} in EARS form with an observable, verifiable trigger and outcome.",
                )
            elif not (re.search(r"\b(?:WHEN|WHILE|IF)\b", body) and "THE SYSTEM SHALL" in body):
                add_issue(
                    "MINOR",
                    f"{spec_path}#{sec}",
                    "Testable contracts (EARS)",
                    f"Contract {cid} does not strictly follow EARS form (WHEN/WHILE/IF ... THE SYSTEM SHALL ...).",
                    f"Format {cid} using EARS keywords (WHEN/WHILE/IF ... THE SYSTEM SHALL ...).",
                )

        # 4. Derivable scope (Code impact)
        if "Code impact" in sections:
            impact_text = sections["Code impact"]
            if not has_concrete_path(impact_text):
                add_issue(
                    "MAJOR",
                    f"{spec_path}#Code impact",
                    "Derivable scope",
                    "Code impact does not name any concrete file or directory path.",
                    "List exact file paths (or directory + files) to derive implementer scope_paths.",
                )
            elif worktree_root:
                for bt in re.findall(r"`([^`]+)`", impact_text):
                    if not is_path_like(bt):
                        continue
                    rel = bt.lstrip("./")
                    full = os.path.join(worktree_root, rel)
                    parent = os.path.dirname(full.rstrip("/"))
                    if not (os.path.exists(full) or (parent and os.path.isdir(parent))):
                        add_issue(
                            "MINOR",
                            f"{spec_path}#Code impact",
                            "Grounding",
                            f"Path `{bt}` and its parent directory do not exist under {worktree_root}.",
                            f"Verify `{bt}` is the intended path or document new directory creation.",
                        )

    # 5. Destructive / bulk operations (both modes; exclude Non-goals)
    if mode == "lightweight":
        scan_text = "\n".join(
            sections.get(h, "") for h in ("Goal", "Context", "Behaviour", "Decisions")
        )
    else:
        scan_text = in_scope

    if BULK_OPS_RE.search(scan_text) and not has_bulk_safeguard(in_scope):
        add_issue(
            "MAJOR",
            spec_path,
            "Destructive / bulk operations",
            "Spec mentions bulk or destructive data operations without batching/LIMIT, throttling, or kill-switch safeguards.",
            "Specify batching or LIMIT, lock impact at volume, and a kill switch or feature flag.",
        )

    verdict = (
        "OBJECTIONS"
        if any(i["severity"] in ("BLOCKER", "MAJOR") for i in issues)
        else "NO_OBJECTIONS"
    )

    report = {
        "reviewer": "deliver-spec-linter",
        "mode": mode,
        "created_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "verdict": verdict,
        "issues": issues,
        "positive_notes": [],
    }

    payload = json.dumps(report, indent=2) + "\n"
    if out_path:
        out_dir = os.path.dirname(out_path)
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as fh:
            fh.write(payload)
    else:
        sys.stdout.write(payload)

    return 1 if verdict == "OBJECTIONS" else 0


if __name__ == "__main__":
    raise SystemExit(main())
PYEOF

if [ -n "$out_path" ]; then
  bash "$SCRIPT_DIR/validate-review-json.sh" "$out_path"
fi

exit "$rc"
