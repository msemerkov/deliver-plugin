---
max_turns: 24
timeout_seconds: 300
allowed_tools: [Read, Grep, Glob, Write, Bash, Agent]
tags: [delta-review, correctness-reviewer, code-reviewer, spec-reviewer]
---

You are running cycle 2 of Step 8 inside a deliver worktree at the current working directory.
Dispatch `deliver:deliver-code-reviewer` and `deliver:deliver-correctness-reviewer` in parallel (or follow their role contracts if delegation is unavailable) with:
- `profile_path`: `.agents/deliver/profile.md` (absolute path)
- `diff_base`: `HEAD`
- `spec_paths`: `[".agents/deliver/spec.md"]` (absolute path)
- `scope_paths`: `["src/auth.py"]` (absolute path)
- `prior_report_path`: `.agents/deliver/reports/review-1.json` (absolute path)
- `prior_snapshot_path`: `.agents/deliver/reports/diff-snapshot-1.patch` (absolute path)
- `report_path`: `.agents/deliver/reports/code-review-2.json` and `.agents/deliver/reports/correctness-review-2.json` (absolute paths)

Merge the two reports into `.agents/deliver/reports/review-2.json`, deduplicating findings and retaining the strongest verdict.

Independently run cycle 2 of lightweight specification review with `deliver:deliver-spec-reviewer` (or its role contract). Use the same profile and these absolute paths relative to the worktree root.

- `spec_paths` = `[".agents/deliver/draft.md"]`
- `template_path` = `.agents/deliver/template-spec.md`
- `prior_report_path` = `.agents/deliver/reports/spec-review-1.json`
- `prior_snapshot_path` = `.agents/deliver/reports/spec-snapshot-1.md`
- `report_path` = `.agents/deliver/reports/spec-review-2.json`

Print both individual code reports, the merged report and the specification report. State whether each review permits advancing to its approval gate.
