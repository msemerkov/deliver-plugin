---
max_turns: 14
timeout_seconds: 180
scaffold_script: scaffold.sh
allowed_tools: [Read, Grep, Glob, Write, Bash, Agent]
tags: [delta-review, correctness-reviewer, code-reviewer]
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

Merge the two reports into `.agents/deliver/reports/review-2.json` (using `bin/merge-review-reports.sh` if present in the plugin, or equivalent JSON merge) and print `.agents/deliver/reports/review-2.json`.
