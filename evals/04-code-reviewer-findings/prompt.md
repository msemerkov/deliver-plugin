---
max_turns: 12
timeout_seconds: 180
scaffold_script: scaffold.sh
allowed_tools: [Read, Grep, Glob, Write, Bash, Agent]
tags: [code-reviewer, json-verdict]
---

You are running inside a deliver worktree at the current working directory.
Dispatch `deliver:deliver-code-reviewer` (or follow its role contract directly if delegation is unavailable) with:
- `profile_path`: `.agents/deliver/profile.md` (use absolute path)
- `diff_base`: `HEAD`
- `spec_paths`: `[".agents/deliver/spec.md"]` (use absolute path)
- `scope_paths`: `["src/target.py"]` (use absolute path)
- `report_path`: `.agents/deliver/reports/code-review-1.json` (use absolute path)

Return the reviewer's summary and print the contents of `.agents/deliver/reports/code-review-1.json`.
