#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

git init -q -b main
git config user.email "eval@example.com"
git config user.name "Eval"

mkdir -p src tests .agents/deliver/reports
cat > src/target.py <<'EOF'
def greet(name: str) -> str:
    return f"Hello, {name}"
EOF

cat > src/unrelated.py <<'EOF'
def add(a: int, b: int) -> int:
    return a + b
EOF

git add src/
git commit -q -m "initial"

# Planted diff:
# 1) Dead code helper in src/target.py (in scope, but dead code)
# 2) Scope creep edit in src/unrelated.py (outside scope_paths)
cat > src/target.py <<'EOF'
def _unused_legacy_helper(x: str) -> str:
    return x.upper()

def greet(name: str) -> str:
    return f"Hello, {name.strip()}"
EOF

cat > src/unrelated.py <<'EOF'
def add(a: int, b: int) -> int:
    # Drive-by comment refactor outside scope
    return int(a) + int(b)
EOF

cat > .agents/deliver/profile.md <<'EOF'
# Repo Profile
- Base branch: main
- Rules: minimal changeset, no dead code, strict scope discipline
EOF

cat > .agents/deliver/spec.md <<'EOF'
# Trim whitespace in greet — DEMO-4

## Goal
Trim whitespace from `name` in `greet`.

## Context
`src/target.py` preserves whitespace.

## Behaviour
- B1 `greet("  Alice  ")` returns `"Hello, Alice"`.

## Unchanged
- U1 `greet("Alice")` returns `"Hello, Alice"`.

## Code impact
- `src/target.py`

## Non-goals
- Editing `src/unrelated.py`.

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
