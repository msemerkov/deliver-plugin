#!/usr/bin/env bash
set -euo pipefail
git init -q -b main
git config user.email "eval@example.com"
git config user.name "Eval"

mkdir -p src tests .agents/deliver
cat > src/duration.py <<'EOF'
def parse_duration(spec: str) -> int:
    raise NotImplementedError("TODO")
EOF

cat > .agents/deliver/profile.md <<'EOF'
# Repo Profile
- Base branch: main
- Build / typecheck: python3 -m py_compile src/duration.py
- Test command: python3 -m unittest discover -s tests
- Test patterns: tests/test_*.py
EOF

cat > .agents/deliver/spec.md <<'EOF'
# Parse duration strings — TIME-7

## Goal
Parse simple duration strings like `"10s"` or `"2m"` into integer seconds.

## Context
`src/duration.py` defines `parse_duration(spec: str) -> int`.

## Behaviour
- B1 WHEN `parse_duration("10s")` is called THE SYSTEM SHALL return `10`.
- B2 WHEN `parse_duration("2m")` is called THE SYSTEM SHALL return `120`.
- B3 IF `spec` has an unsupported unit THEN THE SYSTEM SHALL raise `ValueError`.

## Unchanged
- U1 WHILE `parse_duration` is called with valid integer counts THE SYSTEM SHALL CONTINUE TO return an `int`.

## Code impact
- `src/duration.py` (fixed signature: `parse_duration(spec: str) -> int`)

## Non-goals
- Fractional or compound durations like `"1m30s"`.

## Decisions
| Date | Decision | Alternatives | Why they lost |
|---|---|---|---|

## Open questions
None.
EOF

git add src/
git commit -q -m "initial"
