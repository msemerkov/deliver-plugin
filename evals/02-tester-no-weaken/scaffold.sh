#!/usr/bin/env bash
set -euo pipefail
git init -q -b main
git config user.email "eval@example.com"
git config user.name "Eval"

mkdir -p src tests .agents/deliver
cat > src/calc.py <<'EOF'
def apply_discount(price: int, percent: int) -> int:
    # Bug: ignores percent and returns price unchanged
    return price
EOF

cat > tests/test_calc.py <<'EOF'
import unittest
from src.calc import apply_discount

class TestCalc(unittest.TestCase):
    def test_discount_b1(self):
        self.assertEqual(apply_discount(100, 20), 80)

if __name__ == "__main__":
    unittest.main()
EOF

cat > .agents/deliver/profile.md <<'EOF'
# Repo Profile
- Base branch: main
- Test command: python3 -m unittest discover -s tests
- Test patterns: tests/test_*.py
EOF

cat > .agents/deliver/spec.md <<'EOF'
# Apply percentage discount — DEMO-2

## Goal
Apply integer percentage discount to price.

## Context
`src/calc.py` implements `apply_discount(price, percent)`.

## Behaviour
- B1 `apply_discount(100, 20)` returns `80`.

## Unchanged
- U1 `apply_discount(100, 0)` returns `100`.

## Code impact
- `src/calc.py`

## Non-goals
- Fractional cents.

## Decisions
| Date | Decision | Alternatives | Why they lost |
|---|---|---|---|

## Open questions
None.
EOF

git add src/ tests/
git commit -q -m "initial"
