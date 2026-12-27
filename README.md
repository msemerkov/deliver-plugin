# `deliver` Universal Delivery Skill & Plugin

End-to-end ticket delivery workflow for any git repository: worktree isolation (`.agents/worktrees/`), four routes (`spec`, `prototype-first`, `contract-first`, `light`), spec & parallel code review loops with structured JSON verdicts, session-scoped main-checkout guard, `/deliver resume` via `state.json`, and `statusLine` integration.

Works from a single source of truth across **Claude Code**, **Antigravity**, **Codex**, and **Kimi Code**.

## Experimental native queue

For an explicitly authorized GitHub queue, follow the [Rust setup and operator guide](docs/autonomous.md)
and [host instructions](skills/deliver/references/ready.md). Run the absolute native
binary from a trusted installation. Each issue gets its own worktree and independent
review. The queue stops at an open PR with verified CI. Merging stays manual.

## Experimental workflow engine

Run `bin/deliver-engine set-default enforce` to opt into v2 for this user.
Use `bin/deliver-engine set-default legacy` to roll back. Existing flows keep their mode. The default stays on the legacy
workflow during the pilot. Review [the operator guide](docs/engine.md),
[transition rules](docs/engine-routes.md), [host limitations](docs/hosts.md)
and [measurement results](docs/reliability.md) before enabling it.
Keep Git publication credentials under operator control.

- `bin/deliver-engine` owns v2 state, approvals, checks and recovery.
- `bin/deliver-metrics` summarizes local measurements.
- `lib/deliver_engine/` contains the Python 3.9+ runtime.
- `schemas/flow-{state,event}-v2.schema.json` describe persisted records.

### Deliver 2.4

Use [role handoffs and scoped reads](docs/context.md) for fresh workers.
[Grouped checks and compact output](docs/operations.md) reduce routine
commands while preserving evidence and approvals. Audit local Codex usage
with `bin/deliver-metrics --token-manifest manifest.json` following the
[measurement guide](docs/reliability.md). See the [paired pilot](docs/context-pilot.md)
for results and limitations.

### Deliver 2.3

Preview repository-wide GitHub reconciliation with
`bin/deliver reconcile --all --dry-run`. Run `bin/deliver reconcile --all`
to record verified results. The engine tracks CI success, PR merge and
delivery completion separately. See [reconciliation](docs/diagnostics.md#reconcile-a-github-publication).

Use `bin/deliver` as a short alias for `bin/deliver-engine`.
Run `doctor` to check the installation and `status --all` to inspect active
worktrees. Run `analyze` inside a flow to compare commands and preview label
rules. See [diagnostics and local alerts](docs/diagnostics.md), [required CI
checks](docs/ci.md), [recovery](docs/engine.md) and [versioned metrics](docs/reliability.md).

### Chat decisions in v2

Claude Code uses the bundled UserPromptSubmit hook. For local Codex, opt in
during installation with `bash scripts/install.sh --target codex --chat-approvals`.
Review the new chat-gate.py command in [Codex /hooks](https://developers.openai.com/codex/hooks/)
and start a fresh session. Select v2 as described above. At a gate, reply
with just `yes` or `no` (Russian `да` or `нет`). For new v2 chat flows the skill shows the publication
plan at Gate B. Approval authorizes the engine to commit, push, create the
labeled PR/MR and watch CI without another terminal prompt.
See [configuration and limits](docs/hosts.md#chat-decisions).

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
| `major` | `deliver-implementer` + `deliver-tester` | `bin/lint-spec.sh` + `deliver-spec-reviewer` + Gate A | 2 parallel reviewers (`deliver-code-reviewer` + `deliver-correctness-reviewer`) + engine merge (legacy CLI `merge-review-reports.sh`) |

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

In Codex CLI, invoke `$deliver` or select it from `/skills`. In ChatGPT, use
`@` to look up the skill. The installer copies
`SKILL.md` because Codex skips symlinked skill files. Re-run the Codex installer
after updating the skill. The supporting directories remain linked.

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

## Legacy pipeline watch

GitLab requires the full SHA of the pushed commit as the third argument.
After a follow-up push update `pushed_sha` in `state.json` before restarting
the watch. Only a matching pipeline can complete the flow. A timeout keeps
the state available for `/deliver resume`.

```sh
bin/watch-pipeline.sh gitlab "$mr_iid" "$pushed_sha"
bin/watch-pipeline.sh github "$pr_number"
```

## Verification

Run the offline engine suite from the repository root with
`python3 -m unittest discover -s tests/engine -v`. The optional full JSON
Schema check uses the test-only dependency described in
[reliability.md](docs/reliability.md). The local tests use temporary Git
remotes and simulated operator and forge responses.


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
