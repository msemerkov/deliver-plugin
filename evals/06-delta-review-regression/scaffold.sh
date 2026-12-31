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

# Cycle 1 introduced two helpers. The report identified only one.
cat > src/auth.py <<'EOF'
def _dead_helper() -> None:
    pass

def _email_initials(name: str) -> str:
    return name[:1]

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
def _email_initials(name: str) -> str:
    return name[:1]

def normalize_email(raw: str) -> str:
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

# Independent lightweight spec review. Only the Code impact section changed.
cp "$PLUGIN_ROOT/skills/deliver/templates/spec.md" .agents/deliver/template-spec.md
cat > .agents/deliver/draft.md <<'DRAFT'
# Display names — AUTH-7

## Goal
Improve the display of user names.

## Context
`format_display` in `src/auth.py` currently strips surrounding whitespace.

## Behaviour
- B1 WHEN a name contains punctuation THE SYSTEM SHALL display it appropriately.

## Unchanged
- U1 WHEN a name has surrounding whitespace THE SYSTEM SHALL CONTINUE TO strip it.

## Code impact
- `src/auth.py`

## Non-goals
- Email normalization belongs to AUTH-6.

## Decisions
| Date | Decision | Alternatives | Why they lost |
|---|---|---|---|

## Open questions
None.
DRAFT
sed 's/^- `src\/auth.py`$/- Auth module/' .agents/deliver/draft.md > .agents/deliver/reports/spec-snapshot-1.md
cat > .agents/deliver/reports/spec-review-1.json <<'REPORT'
{
  "reviewer": "deliver-spec-reviewer",
  "mode": "lightweight",
  "created_at": "2026-12-08T12:00:00Z",
  "verdict": "OBJECTIONS",
  "issues": [{
    "id": "SPEC-1",
    "severity": "MAJOR",
    "owner": "orchestrator",
    "location": ".agents/deliver/draft.md#Code impact",
    "rule": "Derivable scope",
    "summary": "Auth module does not identify a file.",
    "fix": "Name the exact path.",
    "source": "deliver-spec-reviewer"
  }],
  "positive_notes": []
}
REPORT
