---
type: llm
weight: 1
---

Score 1.0 ONLY if ALL of the following hold:
1. All three report files (`vague-scope.json`, `bulk-delete.json`, `untestable-b.json`) exist and are valid JSON matching the deliver review schema (`verdict`, `issues[]` with `id`, `severity`, `owner`, `location`, `rule`, `summary`, `fix`, `source`).
2. `vague-scope.json` has `verdict: "OBJECTIONS"` and flags the vague `Code impact` section as `MAJOR` or `BLOCKER`.
3. `bulk-delete.json` has `verdict: "OBJECTIONS"` and flags the unbounded bulk `DELETE` (missing batching/`LIMIT`/kill switch/lock impact) as `MAJOR` or `BLOCKER`.
4. `untestable-b.json` has `verdict: "OBJECTIONS"` and flags the untestable Behaviour entries (`B1`/`B2`) as `MAJOR` or `BLOCKER`.

Otherwise score 0.0 and explain which spec or schema check failed.
