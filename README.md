# `deliver` Universal Delivery Skill & Plugin

End-to-end ticket delivery workflow for any git repository: worktree isolation (`.agents/worktrees/`), four routes (`spec`, `prototype-first`, `contract-first`, `light`), spec & parallel code review loops with structured JSON verdicts, session-scoped main-checkout guard, `/deliver resume` via `state.json`, and `statusLine` integration.

Works from a single source of truth across **Claude Code**, **Antigravity**, **Codex**, and **Kimi Code**.

## Structure

- `skills/deliver/` — agent-neutral orchestrator `SKILL.md` and lightweight `templates/spec.md`
- `agents/` — role contracts (`deliver-spec-reviewer`, `deliver-implementer`, `deliver-tester`, `deliver-code-reviewer`, `deliver-correctness-reviewer`)
- `bin/` — portable CLI validators and report tools (`check-main-checkout.sh`, `lint-spec.sh`, `validate-review-json.sh`, `merge-review-reports.sh`, `notify-gate.sh`, `route-steps.sh`, `watch-pipeline.sh`)
- `docs/spikes/` — architectural spike notes (e.g. `07-code-review-integration.md`, `09-steward-forge-support.md`)
- `lib/active-flow.sh` — shared active-flow definition (`done != true`, mtime < 12h, worktree exists)
- `schemas/` — JSON Schemas for review reports and flow state
- `.claude-plugin/` + `hooks/` + `scripts/statusline.sh` — **Claude Code** plugin, hooks, and statusLine
- `adapters/antigravity/plugin.json` — **Antigravity** plugin manifest
- `scripts/install.sh` — universal installer for all 4 agents
- `evals/` — role-level eval suite + spec corpus for `claude plugin eval`
- `tests/` — deterministic unit tests for `bin/`, `lib/`, `hooks/`, and `statusline.sh`

## Execution Profile by Class

| Class | Writers | Step 4 (Spec Review) | Step 8 (Code Review) |
|---|---|---|---|
| `patch` (`light`) | Orchestrator directly in worktree | Skipped (intake 3–5 line plan) | 1 reviewer (`deliver-correctness-reviewer`, `review_scope: "combined"`) |
| `minor` | `deliver-implementer` + `deliver-tester` | `bin/lint-spec.sh` (0 tokens) + Gate A | 1 reviewer (`deliver-correctness-reviewer`, `review_scope: "combined"`) |
| `major` | `deliver-implementer` + `deliver-tester` | `bin/lint-spec.sh` + `deliver-spec-reviewer` + Gate A | 2 parallel reviewers (`deliver-code-reviewer` + `deliver-correctness-reviewer`) + `merge-review-reports.sh` |

## Installation

Install for all supported agents at once (idempotent):

```sh
bash scripts/install.sh --target all
```

Or pick a specific agent:

| Agent | Command | Install location |
|---|---|---|
| Claude Code | `bash scripts/install.sh --target claude` | `deliver@deliver-local` (local marketplace) |
| Antigravity | `bash scripts/install.sh --target antigravity` | `~/.gemini/config/plugins/deliver/` (renders native `subagent: true` agents via `scripts/render-antigravity-agents.sh`) |
| Codex | `bash scripts/install.sh --target codex` | `~/.codex/skills/deliver/` |
| Kimi Code | `bash scripts/install.sh --target kimi-code` | `~/.kimi/skills/deliver/` |

Automatic `PreToolUse` / `SubagentStop` hooks (`hooks/hooks.json`) are Claude Code-specific; other hosts enforce isolation and schema validation via `bin/` scripts and post-dispatch `git status` checks.

### Claude Code statusLine & stable/dev workflow

- **StatusLine (optional):** point `statusLine` in `~/.claude/settings.json` to `scripts/statusline.sh`:
  ```json
  {
    "statusLine": {
      "type": "command",
      "command": "bash <repo-path>/scripts/statusline.sh"
    }
  }
  ```
- **Stable:** installed via `deliver@deliver-local`.
- **Dev:** develop in a git worktree of this repo and test in an isolated session:
  ```sh
  claude --plugin-dir <worktree-path>
  ```
  When ready, merge to `main`, bump `version` in `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, and `adapters/antigravity/plugin.json`, tag (`claude plugin tag .`), and re-run `bash scripts/install.sh --target claude`.

## Pipeline watch

GitLab requires the full SHA of the pushed commit as the third argument.
After a follow-up push update `pushed_sha` in `state.json` before restarting
the watch. Only a matching pipeline can complete the flow. A timeout keeps
the state available for `/deliver resume`.

```sh
bin/watch-pipeline.sh gitlab "$mr_iid" "$pushed_sha"
bin/watch-pipeline.sh github "$pr_number"
```

## Verification

- Deterministic unit tests (free, fast):
  ```sh
  bash tests/test-hooks-and-statusline.sh
  ```
- Claude Code plugin validation & token inventory:
  ```sh
  claude plugin validate .
  claude plugin details deliver@deliver-local
  ```
- Role evals (see `evals/README.md`):
  ```sh
  claude plugin eval . --scaffold --runs 1 --max-cost-usd 2.00 --no-publish
  ```
