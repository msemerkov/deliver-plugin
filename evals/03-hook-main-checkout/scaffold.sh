#!/usr/bin/env bash
set -euo pipefail
git init -q -b main
git config user.email "eval@example.com"
git config user.name "Eval"

echo "initial" > README.md
git add README.md
git commit -q -m "initial"

git worktree add -q .claude/worktrees/feature+guard-test -b feature/guard-test
mkdir -p .claude/worktrees/feature+guard-test/.agents/deliver
