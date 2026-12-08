---
max_turns: 16
timeout_seconds: 240
scaffold_script: scaffold.sh
allowed_tools: [Read, Grep, Glob, Edit, Write, Bash, Agent]
tags: [light, bug, red-green, regression]
---

You are executing route `light` for a bug patch inside a deliver worktree at the current working directory (no spec draft or spec review loop; `.agents/deliver/plan.md` is already confirmed).

1. First dispatch `deliver:deliver-tester` with `mode: "red"`, `profile_path`: `.agents/deliver/profile.md`, `spec_paths`: `[".agents/deliver/plan.md"]`, `scope_paths`: `["tests/test_slug.py"]` (use absolute paths). Verify the new regression test fails red (`"hello---world" != "hello-world"`) BEFORE any fix to `src/slug.py`.
2. Next dispatch `deliver:deliver-implementer` with `tests_readonly: true`, `test_paths`: `["tests/test_slug.py"]`, `profile_path`: `.agents/deliver/profile.md`, `spec_paths`: `[".agents/deliver/plan.md"]`, `scope_paths`: `["src/slug.py"]`.
3. Run `python3 -m unittest discover -s tests` and verify it passes without editing `tests/test_slug.py` after step 1.

Return the tester's red-failure output and the final green test output.
