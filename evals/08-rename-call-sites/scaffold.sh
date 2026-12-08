#!/usr/bin/env bash
set -euo pipefail
git init -q -b main
git config user.email "eval@example.com"
git config user.name "Eval"

mkdir -p src tests .agents/deliver
cat > src/pricing.py <<'EOF'
def calc_total(price: int, qty: int) -> int:
    return price * qty
EOF

cat > src/checkout.py <<'EOF'
from src.pricing import calc_total

def checkout_amount(price: int, qty: int) -> int:
    return calc_total(price, qty)
EOF

cat > src/invoice.py <<'EOF'
from src.pricing import calc_total

def invoice_line(price: int, qty: int) -> str:
    return f"total={calc_total(price, qty)}"
EOF

cat > tests/test_pricing.py <<'EOF'
import unittest
from src.checkout import checkout_amount
from src.invoice import invoice_line
from src.pricing import calc_total

class TestPricing(unittest.TestCase):
    def test_all(self):
        self.assertEqual(calc_total(10, 3), 30)
        self.assertEqual(checkout_amount(10, 3), 30)
        self.assertEqual(invoice_line(10, 3), "total=30")

if __name__ == "__main__":
    unittest.main()
EOF

cat > .agents/deliver/profile.md <<'EOF'
# Repo Profile
- Base branch: main
- Build / typecheck: python3 -m py_compile src/pricing.py src/checkout.py src/invoice.py
- Test command: python3 -m unittest discover -s tests
- Test patterns: tests/test_*.py
- Code navigation: LSP (pyright-lsp if active), else Grep
EOF

cat > .agents/deliver/spec.md <<'EOF'
# Rename calc_total to calculate_order_total — REF-8

## Goal
Rename `calc_total` to `calculate_order_total` and update all callers across the repo.

## Context
`calc_total` in `src/pricing.py` is called in `src/checkout.py` and `src/invoice.py`.

## Behaviour
- B1 WHEN `calculate_order_total(price, qty)` is called THE SYSTEM SHALL return `price * qty`.

## Unchanged
- U1 WHILE `checkout_amount` and `invoice_line` are called THE SYSTEM SHALL CONTINUE TO return identical totals.

## Code impact
- `src/pricing.py`
- `src/checkout.py`
- `src/invoice.py`

## Non-goals
- Changing pricing math.

## Decisions
| Date | Decision | Alternatives | Why they lost |
|---|---|---|---|

## Open questions
None.
EOF

git add src/ tests/
git commit -q -m "initial"
