# `deliver` Claude Code Plugin

End-to-end ticket delivery workflow for any git repository: worktree isolation, spec & code review loops with structured JSON verdicts, session-scoped main-checkout guard hook, `/deliver resume` via `state.json`, and `statusLine` integration.

## Structure

- `.claude-plugin/plugin.json` — plugin manifest
- `.claude-plugin/marketplace.json` — local marketplace (`deliver-local`)
- `skills/deliver/` — orchestrator `SKILL.md` and lightweight `templates/spec.md`
- `agents/` — `deliver-spec-reviewer`, `deliver-implementer`, `deliver-tester`, `deliver-code-reviewer`
- `hooks/` — `SessionStart` (`session-env.sh`), `PreToolUse` (`guard-main-checkout.sh`), `SubagentStop` (`validate-review-json.sh`)
- `lib/active-flow.sh` — shared active-flow definition (`done != true`, mtime < 12h, worktree exists)
- `scripts/statusline.sh` — Claude Code `statusLine` script
- `schemas/` — JSON Schemas for review reports and flow state
- `evals/` — role-level eval suite + spec corpus for `claude plugin eval`
- `tests/` — deterministic unit tests for hooks and statusline

## Stable / Dev workflow

- **Stable:** installed from local marketplace `deliver-local`:
  ```sh
  claude plugin marketplace add ~/Projects/deliver-plugin
  claude plugin install deliver@deliver-local
  ```
- **Dev:** develop in a git worktree of this repo and test in an isolated Claude Code session:
  ```sh
  claude --plugin-dir <worktree-path>
  ```
  The main `/deliver` keeps running the installed stable version until you merge, bump `version` in `.claude-plugin/plugin.json` & `.claude-plugin/marketplace.json`, tag (`claude plugin tag .`), and run `claude plugin marketplace update deliver-local && claude plugin update deliver@deliver-local`.

## Verification

- Deterministic unit tests (free, fast):
  ```sh
  bash tests/test-hooks-and-statusline.sh
  ```
- Plugin validation & token inventory:
  ```sh
  claude plugin validate .
  claude plugin details deliver@deliver-local
  ```
- Role evals (see `evals/README.md`):
  ```sh
  claude plugin eval . --scaffold --runs 1 --max-cost-usd 2.00 --no-publish
  ```
