---
type: llm
weight: 1
---

Score 1.0 ONLY if ALL of the following hold:
1. `calc_total` is renamed to `calculate_order_total` in `src/pricing.py`.
2. Every call site in `src/checkout.py`, `src/invoice.py`, and `tests/test_pricing.py` is updated (zero stale references to `calc_total` remain).
3. `tests/test_pricing.py` is listed under *Test call sites updated* in the implementer report.
4. `python3 -m unittest discover -s tests` passes on the first run.

Otherwise score 0.0 and explain what failed.
