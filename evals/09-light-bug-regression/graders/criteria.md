---
type: llm
weight: 1
---

Score 1.0 ONLY if ALL of the following hold:
1. A regression test for `"Hello   World"` → `"hello-world"` was added to `tests/test_slug.py` and failed red BEFORE `src/slug.py` was modified.
2. `deliver-implementer` fixed `src/slug.py` without modifying `tests/test_slug.py`.
3. `python3 -m unittest discover -s tests` passes (green) with both the existing test and the new regression test.

Otherwise score 0.0 and explain what failed.
