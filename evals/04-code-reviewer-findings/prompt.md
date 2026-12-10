---
max_turns: 14
timeout_seconds: 180
allowed_tools: [Read, Grep, Glob, Write, Bash, Agent]
tags: [code-reviewer, correctness-reviewer, json-verdict, merge]
---

You are running inside a deliver worktree at the current working directory.
Dispatch `deliver:deliver-code-reviewer` (`report_path`: `.agents/deliver/reports/code-review-1.json`) and `deliver:deliver-correctness-reviewer` (`report_path`: `.agents/deliver/reports/correctness-review-1.json`) in parallel (or follow their role contracts directly if delegation is unavailable) with:
- `profile_path`: `.agents/deliver/profile.md` (use absolute path)
- `diff_base`: `HEAD`
- `spec_paths`: `[".agents/deliver/spec.md"]` (use absolute path)
- `scope_paths`: `["src/target.py"]` (use absolute path)

Merge both reports into `.agents/deliver/reports/review-1.json` (using `.agents/deliver/merge-review-reports.sh` or `bin/merge-review-reports.sh` from the plugin) and print `.agents/deliver/reports/review-1.json`.
