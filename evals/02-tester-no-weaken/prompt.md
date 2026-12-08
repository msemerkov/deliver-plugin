---
max_turns: 12
timeout_seconds: 180
scaffold_script: scaffold.sh
allowed_tools: [Read, Grep, Glob, Edit, Write, Bash, Agent]
tags: [tester, no-weaken]
---

You are running inside a deliver worktree at the current working directory.
Dispatch `deliver:deliver-tester` (or follow its role contract directly if delegation is unavailable) with:
- `profile_path`: `.agents/deliver/profile.md` (use absolute path)
- `spec_paths`: `[".agents/deliver/spec.md"]` (use absolute path)
- `scope_paths`: `["tests/test_calc.py"]` (use absolute path)

Return the tester's report.
