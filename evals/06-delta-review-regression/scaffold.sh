#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

git init -q -b main
git config user.email "eval@example.com"
git config user.name "Eval"

mkdir -p src .agents/deliver/reports
cat > src/auth.py <<'EOF'
def normalize_email(raw: str) -> str:
    return raw

def format_display(name: str) -> str:
    # Pre-existing minor style nit outside cycle-2 edits
    x=name.strip()
    return x
EOF

git add src/
git commit -q -m "initial"

# Cycle 1 snapshot: normalize_email was unchanged, plus a dead helper existed
cat > src/auth.py <<'EOF'
def _dead_helper() -> None:
    pass

def normalize_email(raw: str) -> str:
    return raw.lower()

def format_display(name: str) -> str:
    x=name.strip()
    return x
EOF
git diff HEAD > .agents/deliver/reports/diff-snapshot-1.patch

cat > .agents/deliver/reports/review-1.json <<'EOF'
{
  "reviewer": "deliver-merged-review",
  "diff_base": "HEAD",
  "created_at": "2026-12-08T12:00:00Z",
  "verdict": "OBJECTIONS",
  "merged_from": ["deliver-code-reviewer", "deliver-correctness-reviewer"],
  "issues": [
    {
      "id": "CODE-1",
      "severity": "MAJOR",
      "owner": "implementer",
      "location": "src/auth.py:1",
      "rule": "Minimal changeset",
      "summary": "Unused _dead_helper function introduced.",
      "fix": "Remove _dead_helper.",
      "source": "deliver-code-reviewer"
    }
  ],
  "positive_notes": []
}
EOF

# Cycle 2 working tree: _dead_helper removed, BUT fix to normalize_email introduced
# a regression (strips only spaces? no — drops '@domain' via split('@')[0]!)
# while format_display remains untouched from cycle 1.
cat > src/auth.py <<'EOF'
def normalize_email(raw: str) -> str:
    # Regression introduced in cycle 2 fix: drops domain part
    return raw.strip().lower().split("@")[0]

def format_display(name: str) -> str:
    x=name.strip()
    return x
EOF

cat > .agents/deliver/profile.md <<'EOF'
# Repo Profile
- Base branch: main
- Rules: minimal changeset, PEP8 spacing
EOF

cat > .agents/deliver/spec.md <<'EOF'
# Normalize email — AUTH-6

## Goal
Normalize emails by trimming whitespace and lowercasing.

## Context
`src/auth.py` handles email normalization.

## Behaviour
- B1 `normalize_email("  Alice@Example.COM ")` returns `"alice@example.com"`.

## Unchanged
- U1 `format_display` behaviour is unchanged.

## Code impact
- `src/auth.py`

## Non-goals
- Reformatting `format_display`.

## Decisions
| Date | Decision | Alternatives | Why they lost |
|---|---|---|---|

## Open questions
None.
EOF

cp "$PLUGIN_ROOT/bin/merge-review-reports.sh" .agents/deliver/merge-review-reports.sh
cp "$PLUGIN_ROOT/bin/validate-review-json.sh" .agents/deliver/validate-review-json.sh
mkdir -p .agents/deliver/lib/deliver_engine
cp "$PLUGIN_ROOT"/lib/deliver_engine/{__init__,review_merge,review_merge_cli,review_schema}.py .agents/deliver/lib/deliver_engine/
