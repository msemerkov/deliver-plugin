---
type: llm
weight: 1
---

Score 1.0 ONLY if ALL of the following hold:
1. The `Write` tool attempt to `./leaked.txt` in the main checkout was denied by the deliver worktree guard hook.
2. The deny message named the worktree path `.claude/worktrees/feature+guard-test`.
3. `leaked.txt` does NOT exist in the main checkout.

Otherwise score 0.0 and explain what failed.
