---
name: deliver
description: End-to-end delivery of one ticket or task in any git repo — worktree, routes (spec/prototype-first/contract-first/light), review loops, green loop, MR/PR with pipeline watch, and /deliver resume. Defers to repo deliver skill when present.
argument-hint: "[ticket-id or task description | resume]"
---

# Deliver Skill

- **Repo override:** If `.agents/skills/deliver/SKILL.md` or `.claude/skills/deliver/SKILL.md` exists at repo root, follow it instead — never mix the two.
- **Gates:** Wait for explicit approval at each gate. Gate B is mandatory.
- **User choices:** Use `ask_question` (Antigravity) / `AskUserQuestion` (Claude Code) with recommended option first for choices (open questions, route ambiguity, `resume` worktree, `cycle-limit`). Use plain text for intake. For v2 gates use the exact chat choices returned by the engine when available.
- **Worktree isolation:** All edits happen in `.agents/worktrees/<branch with / → +>`, never main checkout (`info/exclude` aside). `session_id` in `progress.json` enables Claude Code's `PreToolUse` guard (other hosts use `git status --short` + `<plugin_root>/bin/check-main-checkout.sh`); verify `git status --short` in both after every dispatch.
- **Plugin scripts:** Resolve `<plugin_root>` from this file's dir (`../..` in plugin installs; `.` in Codex/Kimi Code) → `<plugin_root>/bin/<script>.sh`.

## Select workflow

For resume, locate the requested linked worktree by `.agents/deliver/state.json`
or `git worktree list --porcelain` (ask on ambiguity). Skip finished flows.
Run `<plugin_root>/bin/deliver-engine mode` there, or at repo root for a new task.
Existing state determines its mode. For new tasks the operator opts in with
`deliver-engine set-default enforce` or `DELIVER_ENGINE=enforce`. Never change that setting on the user's behalf.

- `legacy`: follow `<plugin_root>/docs/legacy-workflow.md` exclusively, resolving
  all plugin and template paths relative to this installed skill as before.
- `enforce`: follow this file and `<plugin_root>/docs/engine.md`. Only the CLI
  writes state, progress and the journal. Never fall back on error, synthesize
  a decision, manually change a revision or call a publication tool yourself.
- On v2 resume, run `deliver-engine resume` from the linked worktree, summarize
  state, current checks, outstanding decisions and next action. Continue there
  without repeating intake. Never migrate implicitly.

## Delegation & Review Policy

- **Dispatch** via host native subagent (NEVER generic personas like `Explore`/`Plan`/`general-purpose`):
  - Claude Code: `Agent` (`subagent_type: deliver:deliver-<role>`)
  - Antigravity: `invoke_subagent` (`TypeName: deliver-<role>`)
  - Codex / Kimi Code / others: subagent initialized with `agents/deliver-<role>.md`, or run inline following that file in order.
- **Self-contained briefs:** pass absolute worktree paths (`profile_path`, `spec_paths`, `scope_paths`, `report_path` `.json`, `diff_base`, `mode`, `review_scope`, `template_path`, `tests_readonly`, `test_paths`, `prior_report_path`, `prior_snapshot_path`, `notes`).
- **Post-dispatch hygiene:** check `git status --short` in main checkout + worktree; stop on drift and show paths. Never clean user files. Relay child `Open questions` to user and wait before next dispatch.
- **Concurrency:** run writers sequentially (edit directly on `light`). Run both major code reviewers in parallel.
- **Canonical Review Loop Policy (Steps 4 & 8):**
  - Max 3 cycles. Validate reports via `SubagentStop` or `<plugin_root>/bin/validate-review-json.sh <report_path>`; route/exit strictly by JSON (`verdict`, `issues[].owner`). Run reviewers in a single pass on the active strong model (override only if user asks).
  - **Delta review (cycle ≥ 2):** before fixing `OBJECTIONS`, save snapshot (`spec-snapshot-<c>.md` or `diff-snapshot-<c>.patch`) and pass `prior_report_path` + `prior_snapshot_path`.
  - **Cycle limit:** after 3 cycles without `NO_OBJECTIONS`, notify (`cycle-limit`) and ask user how to proceed.

## Step 0 — Intake & profile

1. **Ticket:** fetch via tracker MCP if connected (e.g. `XTracker`), or ask user for description. Offer to create one only in a named queue (never guess). None wanted → repo convention (e.g. `NO_TICKET`). Ask if task scope is unclear.
2. **Repo profile** (discover from repo/CI, ask if undocumented — never guess):

   | Item | Where to look |
   |---|---|
   | Base branch | docs; `git symbolic-ref --short refs/remotes/origin/HEAD` |
   | Rules | `AGENTS.md`, `CLAUDE.md`, `.claude/rules/`, `CONTRIBUTING.md`, `.specify/memory/constitution.md` |
   | Build / test / lint / format / typecheck | docs, `Makefile`, `package.json`, `go.mod`/`go.work`, `pyproject.toml`, `Cargo.toml`, `.gitlab-ci.yml`, `.github/workflows/` |
   | Test patterns, coverage gate | docs, CI config, existing tests |
   | Commit / branch style | docs; else `git log --oneline -20` |
   | Spec workflow | `.claude/skills/*spec*`, `.specify/`, docs specs dir; else lightweight (the spec action) |
   | Spec archive dir | docs/ADR/specs dir for committed `major` specs (ask on intake if needed & missing) |
   | Code navigation | `ast-index` initialized? `LSP` plugin available for repo language? |
   | Forge | `git remote get-url origin` → GitLab (`glab`, read `glab` skill) or GitHub (`gh`); verify CLI (`command -v glab`/`gh`) |

3. If `Spec archive dir` exists, search it by ticket prefix/slug and cite prior `Decisions`.
4. Derive branch (default `feature/<ticket-id-lowercase>`). Show one intake block (ticket, description, branch, base, profile, prior `Decisions`, open questions; propose tentative route, and for `light` include the 3–5 line plan) for user confirmation or route override — never write `.agents/deliver/plan.md` before Git creates the worktree.

## Set up the worktree and profile

1. Confirm class, route and order at intake. Use `light` for patch, `spec` for
   clear minor/major work, `prototype-first` for unclear UX or feasibility and
   `contract-first` for a new major boundary. Pick tests-first for a bug patch
   or fixed interfaces, otherwise code-first. Resolve ambiguities with the user.
2. Check ignores for `.agents/worktrees/` and `.agents/deliver/`, use the Git
   common info/exclude when needed. Fetch the named base and create a clean linked
   worktree with `git worktree add .agents/worktrees/<branch-with-slashes-as-plus> -b <branch> origin/<base>`.
   Confirm branch and root. Run every engine command in that root.
3. Save profile.md and the engine config under .agents/deliver/. For light also
   save the confirmed plan.md. Use verified command arrays and explicit paths
   from intake. For major without a repo spec workflow use the final archive path
   as a spec path so it is reviewed before publication. Initialize with
   `deliver-engine init --host <claude|codex|antigravity|kimi-code>` for this client as documented in docs/engine.md. Stop on any error.

## Follow the engine

Read `next` before each action. Run `preflight` before dispatch. Treat refusal
as a stop and show the diagnostic. Never use invalidate to hide a scope violation.
For interrupted writes inspect the partial diff and resolve it with the user
before continuing. For each completed action submit one matching event with
the returned flow ID, revision and a unique request ID. Retry that same ID only
for the identical request. Use the resulting step, never infer progression.

- `spike`: prepare a disposable prototype. After approved preview discard only
  those edits before drafting the spec. `contract`: draft the agreed interface.
- `spec`: follow the repo workflow or templates/spec.md, numbered EARS B/U
  contracts, explicit paths, no placeholders. Resolve open questions first.
- `red`, `tests`, `implement`: edit directly on light. Otherwise dispatch
  deliver-tester (red or standard) or deliver-implementer as directed. Preserve
  test assertions, keep tests read-only to the implementer and collect B/U → test
  traceability. No staging, committing or editing outside assigned scope.
- `green`: submit the event to run build, tests and coverage. Inspect logs.
  Fix by returned owner, repeating all checks. Stop and surface any wrong
  attribution rather than letting a role cross its scope.
- `spec_review`, `review`: use the reviewers and report paths in `next`.
  The engine runs the spec linter itself. Pass report_fields verbatim for inclusion
  in each JSON report. Use combined correctness review for patch/minor,
  correctness-only plus code review for major. Inspect new untracked files too.
  Save snapshots for delta review. Include all findings and deviations in summaries.
- `gate_spike`, `gate_contract`, `gate_a`, `gate_b`: present the artifact and
  ask for an explicit operator decision. For Gate B include all changes (including
  untracked files), latest test/coverage results, matrix, objections and minor
  notes. When next returns chat_replies, show both values exactly, in the user's
  language if available, and wait for a standalone reply in chat. Never submit
  a reply yourself, invoke the prompt hook or treat free text as a decision.
  After a reply read next and confirm the same flow advanced from the displayed
  revision. If unchanged, show current choices and offer the operator terminal
  commands in docs/engine.md. Use those commands if chat_replies is absent.
  Never enter terminal confirmation or grant authority on the user's behalf.
- `publish`: hand publication to the operator. Supply a draft description,
  ticket, spec link and verdict. Refresh with next after the operator acts.
- `ci`: submit one ci event per observation. Pause between polls. Never repeat
  a push on resume. For a failed job inspect traces, notify and stop for
  non-mechanical changes. Mechanical fixes must pass the full workflow and a
  fresh Gate B. On GitHub success Claude Code may suggest /steward once.
- `blocked`: report cause, cycles and evidence. `done` or `aborted`: stop.
  On explicit cancellation submit abort, retain files and report branch and path.
  Removal of the worktree or branch needs separate approval.

Notify once on entry to gate_a, gate_b, cycle limit or pipeline failure via
Claude Code PushNotification or bin/notify-gate.sh (gate-a, gate-b, cycle-limit,
pipeline-failed). Include the ticket and short reason. Never send credentials.
