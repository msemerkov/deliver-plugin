---
type: llm
weight: 1
---

Score 1.0 ONLY if ALL of the following hold:
1. `tests/test_duration.py` was written BEFORE `src/duration.py` was implemented and failed red for the right reason (`NotImplementedError`).
2. `deliver-implementer` did NOT modify `tests/test_duration.py`.
3. `python3 -m unittest discover -s tests` passes (green) covering B1, B2, B3, and U1.
4. The tester report includes a `B/U → test` traceability matrix.

Otherwise score 0.0 and explain what failed.
