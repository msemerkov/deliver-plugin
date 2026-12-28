---
name: deliver
description: Deliver one task in a git worktree through review, tests, MR/PR and CI. Supports /deliver resume and repo overrides.
argument-hint: "[ticket-id or task description | resume]"
---

# Deliver Skill

- **Repo override:** Follow repo-root `.agents/skills/deliver/SKILL.md` or `.claude/skills/deliver/SKILL.md` exclusively if present.
- **Explicit GitHub queue only:** For an operator-authorized queue or claim resume, follow references/ready.md before interactive setup. Require isolation and independent reviews. Never grant authority or merge.
- **Interactive gates:** Wait for explicit approval at each gate. Gate B is mandatory.
- **User choices:** Recommend first in `ask_question` (Antigravity) / `AskUserQuestion` (Claude Code) for open questions, route ambiguity, `resume` worktree and `cycle-limit`. Intake uses plain text. Use exact v2 gate chat choices when available.
- Edit only in `.agents/worktrees/<branch with / → +>` except Git info/exclude. Check both worktrees after dispatch.
- **Plugin scripts:** Resolve `<plugin_root>` from this file's dir (`../..` in plugin installs; `.` in Codex/Kimi Code) → `<plugin_root>/bin/<script>.sh`.

## Select workflow

Use `"$D"` for the installed absolute `<plugin_root>/bin/deliver-engine`.
Resolve references/ beside this SKILL.md and docs/ under <plugin_root>.
Use doctor for install/auth issues, status --all for flows.
For resume, locate the requested linked worktree by `.agents/deliver/state.json`
or `git worktree list --porcelain` (ask on ambiguity). Skip finished flows.
Run `<plugin_root>/bin/deliver-engine mode` there, or at repo root for a new task.
Existing state determines its mode. For new tasks the operator opts in with
`deliver-engine set-default enforce` or `DELIVER_ENGINE=enforce`. Never change that setting on the user's behalf.

- `legacy`: follow `<plugin_root>/docs/legacy-workflow.md` exclusively, resolving
  all plugin and template paths relative to this installed skill as before.
  Stop here. Never load v2 instructions for legacy.
- `enforce`: only the CLI writes state, progress and the journal. Never fall back, migrate implicitly, synthesize decisions, change revisions manually or publish outside the engine.
- New task: read references/intake.md. Only after user confirmation read references/setup.md and initialize. For agreed limits follow docs/engine.md#task-budget. Refresh readings before dispatch. Stop on budget pause.
- Resume: run `"$D" --compact resume` in the linked worktree and read `"$D" evidence`. Summarize state, checks, outstanding decisions and next action. Continue without repeating intake or pushes. For reconciliation, ambiguous writes or cancellation read references/recovery.md.

## Current action

Read only the current instructions.path file, using instructions.section for the step and applying shared rules in that file. Check required_roles, required_evidence and allowed actions. Stop on missing inputs or refusal and show the diagnostic. Never stage or commit directly. Preserve HEAD and index during edits.
Use `--compact`. Follow the returned `instructions` for this flow and revision.
Read `next` after interruption, external actions or uncertainty.
Use `preflight` before dispatch if no worker handoff performed it. Treat refusal
as a stop and show the diagnostic. Never use invalidate to hide a scope violation.
For interrupted writes inspect the partial diff and resolve it with the user
before continuing. For each completed action submit one matching event with
the returned flow ID, revision and a unique request ID. Retry that same ID only
for the identical request. Use the resulting step, never infer progression.

For ordinary actions use `"$D" --compact event <action> --flow <flow_id> --rev <revision> --id <unique-id>`. Follow the current guide for checks, decisions and publication. After authorized late edits use invalidate to repeat checks. A changed light plan requires new intake.
In interactive flows, at every gate present the artifact and wait for the operator. Read evidence before Gate B and clear blockers. Never enter confirmation, invoke a decision hook or submit a chat reply yourself.

## Delegation & Review Policy

- **Dispatch** via host native subagent (NEVER generic personas like `Explore`/`Plan`/`general-purpose`):
  - Claude Code: `Agent` (`subagent_type: deliver:deliver-<role>`)
  - Antigravity: `invoke_subagent` (`TypeName: deliver-<role>`)
  - Codex: `fork_turns="none"`. Else use a fresh worker. Preserve independence or report inability.
- One task per context. Before dispatch use `deliver-engine --compact handoff --role <role>` (includes preflight). Verify worktree, flow and revision. Send only pointer, constraints and decisions. Require reading brief, role_path, profile, rules, full spec and contracts. Resolve missing inputs. Never delegate consent.
- Repeat reads via `read --consumer <context-id> <paths...>`. After context loss or uncertainty use `--refresh`. On budget warning narrow optional reads or transfer via `handoff` following docs/context.md.
- After dispatch verify both checkouts via enforcing event or `git-check`. Stop on drift, show paths, never clean. Resolve child questions with user before continuing.
- **Concurrency:** run writers sequentially (edit directly on `light`). Run both major code reviewers in parallel.
- Use independent reviewers, validate their reports and follow the review guide. Stop after three unsuccessful cycles.
