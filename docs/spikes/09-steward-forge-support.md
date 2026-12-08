# Spike: `/steward` Support Across Forges (Backlog Item 9)

Date: 2026-12-08

## Question

Does Claude Code's built-in `/steward` command support GitLab Merge Requests as
well as GitHub Pull Requests, and when should Step 9 suggest it?

## Findings

1. **GitHub PRs only:** `/steward` (like `/ship`) natively targets **GitHub Pull
   Requests** using the `gh` CLI and GitHub PR workflows / Claude GitHub App.
   It watches an open PR to handle review comments, merge conflicts, and
   failing checks.
2. **GitLab not natively supported:** `/steward` does not have built-in
   support for GitLab Merge Requests (`glab`).
3. **User-invoked only:** `/steward` carries `disable-model-invocation: true`,
   so Claude cannot invoke it automatically at the end of Step 9.
4. **Pipeline watch stays as-is:** Step 9's background Bash loop (`glab api` /
   `gh pr checks --watch`) consumes zero tokens while waiting and yields one
   notification on terminal status.

## Decision

- Keep Step 9's background Bash pipeline watch unchanged for both forges.
- In Step 9's final report, append a one-line suggestion to run `/steward`
  **only when the repository forge is GitHub** (and running in Claude Code).
  Omit the `/steward` hint on GitLab repositories.
