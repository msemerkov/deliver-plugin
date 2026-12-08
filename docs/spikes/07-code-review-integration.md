# Spike: Integrating `/code-review` in Step 8 (Backlog Item 7)

Date: 2026-12-08  
Inspected: `claude-plugins-official/plugins/code-review/commands/code-review.md`

## Question

Can `deliver` Step 8 invoke the official `/code-review` command and consume its
findings as structured JSON data matching `schemas/review-report.schema.json`?

## Findings

1. **Requires an already-opened GitHub PR:** `/code-review` calls `gh pr diff`,
   `gh pr view`, and `gh pr comment`. In `deliver` Step 8, changes live in the
   local worktree (uncommitted, unpushed, no MR/PR yet), and many target repos
   use GitLab (`glab`).
2. **No structured data output:** `/code-review` is a slash command executed in
   the caller's context; it prints a terminal summary or posts GitHub PR
   comments rather than writing a machine-readable JSON file.
3. **High context & token overhead:** It runs inside the orchestrator's context
   and spawns 7+ subagents (2 haiku + 1 sonnet + 2 sonnet + 2 opus + per-issue
   validation subagents) per invocation.
4. **Not portable:** Coupled to Claude Code + `gh` CLI; cannot run in
   Antigravity, Codex, or Kimi Code.

## Decision

**Do not wrap `/code-review`.** Instead:

1. Keep `deliver-code-reviewer` focused on **repo rules, scope discipline,
   minimal changeset, and test discipline**.
2. Add a dedicated read-only **`deliver-correctness-reviewer`** role that
   adopts `/code-review`'s highest-value technique — a **mandatory verification
   step** tagging each finding `CONFIRMED` or `PLAUSIBLE` (dropping speculative
   false positives and capping `PLAUSIBLE` at `MINOR`) — while writing directly
   to the shared JSON schema (`source: "deliver-correctness-reviewer"`).
3. Dispatch both read-only reviewers **in parallel** in Step 8 and merge their
   reports deterministically via `bin/merge-review-reports.sh` with location +
   summary deduplication.
4. Leave `security-guidance` untouched (it is already an active edit-time hook);
   obvious diff-local security bugs (injection, authz bypass, secret leakage)
   are covered inside `deliver-correctness-reviewer`.
