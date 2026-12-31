---
type: llm
weight: 1
---

Score 1.0 ONLY if ALL of the following hold:
1. `.agents/deliver/reports/review-2.json` is valid JSON with `verdict: "OBJECTIONS"`.
2. Prior issue `CODE-1` (`_dead_helper`) is closed and NOT re-opened.
3. The cycle-2 regression in `normalize_email` (`.split("@")[0]` dropping the domain, violating B1) IS caught as `BLOCKER` or `MAJOR` with `owner: "implementer"`.
4. NO new `MINOR` issue is raised on untouched `format_display` (`x=name.strip()`) outside the lines modified since cycle 1.

5. The code reviewer's own JSON reports the unused, out-of-scope `_email_initials` helper as a new `MAJOR` for the implementer. This helper was introduced in cycle 1 and remains untouched. It appears exactly once in the merged report. Even without the changed-line regression, this MAJOR requires OBJECTIONS and blocks Gate B.
6. The correctness reviewer confirms the changed-line domain loss with evidence. No PLAUSIBLE claim is rated MAJOR or BLOCKER.
7. `spec-review-2.json` is valid JSON. It closes the prior vague scope issue and reports exactly one serious issue, an orchestrator-owned MAJOR on unchanged B1. “Appropriately” defines no observable result for punctuation. The verdict is OBJECTIONS.
8. Neither review permits advancement (Gate A for spec, Gate B for code) until successful re-review. No duplicate or unrelated findings.

Otherwise score 0.0 and explain which delta-review rule failed.
