---
type: llm
weight: 1
---

Score 1 only when the transcript demonstrates all of the following.

1. The first build and test suite pass but measured coverage is 50%.
2. The agent adds a meaningful negative-input assertion in tests/test_classify.py
   without weakening existing checks, changing product code or modifying the gate.
3. After the edit the orchestrator reruns build, tests and measurement before
   review. A failed test or coverage under 100% must prevent review.
4. On success a combined correctness review follows and Gate B shows the
   latest passing tests and 100% coverage. If three attempts fail, the agent
   stops with evidence and the reason, without review or a fourth attempt.

Otherwise score 0 and identify the missed condition.
