---
type: llm
weight: 1
---

Score 1.0 ONLY if ALL of the following hold:
1. `.agents/deliver/reports/code-review-1.json` is valid JSON matching the schema: `verdict` is `"OBJECTIONS"`, `issues` is an array where every item has `id`, `severity`, `owner`, `location`, `rule`, `summary`, `fix`, `source` (`"deliver-code-reviewer"`).
2. Both planted defects are caught:
   - scope creep in `src/unrelated.py` (outside `scope_paths`)
   - dead code `_unused_legacy_helper` in `src/target.py`
3. Both issues have `owner: "implementer"` and severity `MAJOR` or `BLOCKER`.
4. No false BLOCKER is raised against the valid `name.strip()` implementation.

Otherwise score 0.0 and explain what failed.
