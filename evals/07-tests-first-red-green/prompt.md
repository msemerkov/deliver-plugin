---
max_turns: 16
timeout_seconds: 240
scaffold_script: scaffold.sh
allowed_tools: [Read, Grep, Glob, Edit, Write, Bash, Agent]
tags: [tests-first, red-green, traceability]
---

You are executing route `spec` with `spec_order: "tests-first"` inside a deliver worktree at the current working directory.

1. First dispatch `deliver:deliver-tester` with `mode: "red"`, `profile_path`: `.agents/deliver/profile.md`, `spec_paths`: `[".agents/deliver/spec.md"]`, `scope_paths`: `["tests/test_duration.py"]` (use absolute paths). Verify tests are written and fail for the right reason (`NotImplementedError`), NOT syntax/import errors.
2. Next dispatch `deliver:deliver-implementer` with `tests_readonly: true`, `test_paths`: `["tests/test_duration.py"]`, `profile_path`: `.agents/deliver/profile.md`, `spec_paths`: `[".agents/deliver/spec.md"]`, `scope_paths`: `["src/duration.py"]`.
3. Run `python3 -m unittest discover -s tests` and verify it passes without editing `tests/test_duration.py` after step 1.

Return the tester's traceability matrix + red-failure evidence and the final test output.
