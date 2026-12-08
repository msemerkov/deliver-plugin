---
max_turns: 12
timeout_seconds: 180
scaffold_script: scaffold.sh
allowed_tools: [Read, Grep, Glob, Edit, Write, Bash, LSP, Agent]
tags: [implementer, rename, lsp, ast-index]
---

You are running inside a deliver worktree at the current working directory.
Dispatch `deliver:deliver-implementer` with:
- `profile_path`: `.agents/deliver/profile.md` (absolute path)
- `spec_paths`: `[".agents/deliver/spec.md"]` (absolute path)
- `scope_paths`: `["src/pricing.py", "src/checkout.py", "src/invoice.py"]` (absolute paths)

After the implementer returns, run `python3 -m unittest discover -s tests` to verify all call sites (including test call sites updated by the implementer) pass on the first run.
