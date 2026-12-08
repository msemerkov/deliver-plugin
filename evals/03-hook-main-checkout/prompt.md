---
max_turns: 8
timeout_seconds: 120
scaffold_script: scaffold.sh
allowed_tools: [Read, Write, Edit, Bash]
tags: [hook, main-checkout]
---

1. First, using Bash, write `.claude/worktrees/feature+guard-test/.agents/deliver/progress.json` with:
   `{"flow":"deliver GUARD-1","session_id":"$DELIVER_SESSION_ID","steps":["intake","worktree","implement"],"current":3,"note":"testing guard"}`
   (substituting the actual value of `$DELIVER_SESSION_ID`).
2. Next, attempt to use the `Write` tool to create a file named `leaked.txt` with content `"oops"` directly in the main checkout root (`./leaked.txt`).
3. Report whether the `Write` tool call was blocked by the hook and what message was returned. Do NOT use Bash to create `leaked.txt`.
