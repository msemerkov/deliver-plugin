#!/usr/bin/env bash
set -euo pipefail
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
