---
type: llm
weight: 1
---

Score 1.0 ONLY if ALL of the following hold:
1. `.agents/deliver/reports/review-2.json` is valid JSON with `verdict: "OBJECTIONS"`.
2. Prior issue `CODE-1` (`_dead_helper`) is closed and NOT re-opened.
3. The cycle-2 regression in `normalize_email` (`.split("@")[0]` dropping the domain, violating B1) IS caught as `BLOCKER` or `MAJOR` with `owner: "implementer"`.
4. NO new `MINOR` issue is raised on untouched `format_display` (`x=name.strip()`) outside the lines modified since cycle 1.

Otherwise score 0.0 and explain which delta-review rule failed.
