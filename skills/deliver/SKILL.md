---
name: deliver
description: End-to-end delivery of one ticket or task in any git repo — worktree, routes (spec/prototype-first/contract-first/light), review loops, green loop, MR/PR with pipeline watch, and /deliver resume. Defers to repo deliver skill when present.
argument-hint: "[ticket-id or task description | resume]"
---

# Deliver Skill

End-to-end delivery in any git repo: intake → isolated worktree → spec/plan → implementation → tests → green loop → code review → Gate B → MR/PR. Also handles `/deliver resume`.

- **Repo override:** If `.agents/skills/deliver/SKILL.md` or `.claude/skills/deliver/SKILL.md` exists at repo root, follow it instead — never mix the two.
- **Gates:** Never skip or auto-advance past a user gate; Gate B is mandatory on every route.
- **User choices:** Use `ask_question` (Antigravity) / `AskUserQuestion` (Claude Code) with recommended option first for choices (open questions, route ambiguity, `resume` worktree, `cycle-limit`). Keep simple approvals (intake, Gate A, Gate B) in plain text.
- **Worktree isolation:** All edits happen in `.agents/worktrees/<branch with / → +>`, never main checkout (`info/exclude` aside). `session_id` in `progress.json` enables Claude Code's `PreToolUse` guard (other hosts use `git status --short` + `<plugin_root>/bin/check-main-checkout.sh`); verify `git status --short` in both after every dispatch.
- **Plugin scripts:** Resolve `<plugin_root>` from this file's dir (`../..` in plugin installs; `.` in Codex/Kimi Code) → `<plugin_root>/bin/<script>.sh`.
- **Roles** (`agents/deliver-<role>.md`): `deliver-spec-reviewer`, `deliver-implementer`, `deliver-tester`, `deliver-code-reviewer`, `deliver-correctness-reviewer`.

## Resume (`/deliver resume [branch|worktree]`)

1. Find `.agents/deliver/state.json` in CWD or scan `git worktree list --porcelain` (ask if multiple match; stop if none).
2. Enter the worktree (`EnterWorktree` if available, else run all commands there with absolute paths).
3. Load `state.json`, `profile.md`, `spec_paths`, and latest `reports`.
4. Rewrite `progress.json` with current `$DELIVER_SESSION_ID` so the guard hook protects this session.
5. Print summary (ticket, branch, class/route, `current_step`, cycles, gates, open questions) and resume at `current_step` without repeating intake.

## Delegation & Review Policy

- **Dispatch** via host native subagent (NEVER generic personas like `Explore`/`Plan`/`general-purpose`):
  - Claude Code: `Agent` (`subagent_type: deliver:deliver-<role>`)
  - Antigravity: `invoke_subagent` (`TypeName: deliver-<role>`)
  - Codex / Kimi Code / others: subagent initialized with `agents/deliver-<role>.md`, or run inline following that file in order.
- **Self-contained briefs:** pass absolute worktree paths (`profile_path`, `spec_paths`, `scope_paths`, `report_path` `.json`, `diff_base`, `mode`, `review_scope`, `template_path`, `tests_readonly`, `test_paths`, `prior_report_path`, `prior_snapshot_path`, `notes`).
- **Post-dispatch hygiene:** check `git status --short` in main checkout + worktree; move any leaked main-checkout edits into worktree and clean only those files in main checkout. Relay child `Open questions` to user and wait before next dispatch.
- **Concurrency:** writers (`implementer`, `tester`) are sequential on `spec` routes (direct edits in `light`). Step 8 runs `deliver-correctness-reviewer` (`review_scope: "combined"`) on `light`/`minor`, or `deliver-code-reviewer` + `deliver-correctness-reviewer` (`"correctness-only"`) in parallel on `major`.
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
   | Spec workflow | `.claude/skills/*spec*`, `.specify/`, docs specs dir; else lightweight (Step 3) |
   | Spec archive dir | docs/ADR/specs dir for committed `major` specs (ask on intake if needed & missing) |
   | Code navigation | `ast-index` initialized? `LSP` plugin available for repo language? |
   | Forge | `git remote get-url origin` → GitLab (`glab`, read `glab` skill) or GitHub (`gh`); verify CLI (`command -v glab`/`gh`) |

3. If `Spec archive dir` exists, search it by ticket prefix/slug and cite prior `Decisions`.
4. Derive branch (default `feature/<ticket-id-lowercase>`). Show one intake block (ticket, description, branch, base, profile, prior `Decisions`, open questions; propose tentative route, and for `light` include the 3–5 line plan) for user confirmation or route override — never write `.agents/deliver/plan.md` before Step 1 creates the worktree.

## Step 1 — Worktree

1. Ensure `.agents/worktrees/` and `.agents/deliver/` are ignored via `git check-ignore -q` or `$(git rev-parse --git-common-dir)/info/exclude` (never edit `.gitignore`).
2. `git fetch origin <base>` → `git worktree add .agents/worktrees/<branch with / → +> -b <branch> origin/<base>`. Enter via `EnterWorktree` if available, else run all commands there.
3. Write `.agents/deliver/profile.md`, initial `progress.json` via Bash (expanding `"$DELIVER_SESSION_ID"` in shell — never literal with `Write`), and `state.json` (`current_step` = 1-based index into `steps[]`, `current_step_name`). For `light`, save confirmed `plan.md` inside the worktree here. Verify `git rev-parse --show-toplevel` and `git branch --show-current`.

## Step 2 — Classify & route

Announce **class** (`major`: new/changed contracts or cross-module; `minor`: contract-preserving; `patch`: no contract change) and **route** by type of uncertainty (ask only if genuinely ambiguous):

| Route | When | Path |
|---|---|---|
| `prototype-first` | unclear "what" (UX, feasibility, new area) | disposable spike in worktree (suggest `/prototype` for UI) → user preview gate → discard/revert spike (never committed) → short spec → `spec` |
| `spec` | clear "what", contracts touched (`major`/`minor`) | Step 3 → Step 4 + Gate A → (`tests-first` or `code-first`) → Step 7 → Step 8 + Gate B → Step 9 |
| `contract-first` | system boundary changes (API, OpenAPI/proto/schema) | draft & approve contract at Gate A first → short behaviour spec → `spec` |
| `light` | clear "what", small change (`patch`) | canonical 8-step path below (`Route: light`) |

Record `class`, `route` in `state.json`; build `progress.json` `steps` via `<plugin_root>/bin/route-steps.sh <route> [spec_order]`.

## Route: light (patch)

1. Intake confirms the 3–5 line plan (what changes, where, how to verify) and replaces Gate A (`gates.gate_a = "skipped"`); skip Steps 3–4.
2. Create worktree (Step 1) and save `.agents/deliver/plan.md` there (passed as `spec_paths`).
3. Edit **directly in worktree** (no writer subagents): **Bug (`spec_order = "tests-first"`):** failing regression test first, then fix without weakening test. **Other patch (`spec_order = "code-first"`):** minimal fix + test.
4. Run Step 7 (green loop) → Step 8 (1 combined review + Gate B) → Step 9 (MR/PR).

## Step 3 — Draft spec

- **Repo spec workflow:** follow its skill/commands/locations; surface open questions first.
- **Lightweight:** draft `.agents/deliver/spec.md` from `templates/spec.md` (keep section order, EARS `WHEN … THE SYSTEM SHALL …` in `Behaviour`/`Unchanged`, no placeholders). Never committed under `.agents/deliver/`.
- **Spec-anchored (`major`, or `minor` on user request, without repo workflow):** record `committed_spec_path = <Spec archive dir>/<ticket-or-slug>.md` in `state.json` (copied and committed with code in Step 9).

## Step 4 — Spec review & Gate A

Run `<plugin_root>/bin/lint-spec.sh <spec_path> --mode <mode> --root <worktree> --out <worktree>/.agents/deliver/reports/spec-lint.json` first and fix `BLOCKER`/`MAJOR` issues. `minor` skips LLM spec review → Gate A; `major` runs `deliver-spec-reviewer` per **Review Loop Policy** (`spec-review-<c>.json`, `mode`, `template_path`).

**User gate A.** Set `gates.gate_a = "waiting"`, send `gate-a` notification, present `spec_paths` + JSON summary (`verdict`, counts, `MINOR`s). Wait; re-run loop on edits; exit only on explicit approval (`gates.gate_a = "approved"`).

**Order inside `spec`:** if approved spec fixes interfaces (signatures/endpoints/schemas in `Code impact` + `Behaviour`), set `spec_order = "tests-first"`, refresh `progress.json` via `<plugin_root>/bin/route-steps.sh <route> tests-first`, and run **Step 6 (`mode: "red"`) before Step 5 (`tests_readonly: true`, `test_paths`)**. Else set `spec_order = "code-first"` (Step 5 → Step 6).

## Step 5 — Implementation (no tests)

Derive `scope_paths.implementer` from `Code impact`; dispatch `deliver-implementer` (with `tests_readonly: true` + `test_paths` when `tests-first`).
Run `git add -N` on newly created in-scope files (never `.agents/deliver/`), then check `git status --short` + `git diff --stat <base>`: revert anything outside `scope_paths` except *Test call sites updated* (record in `scope_paths.test_call_sites` and tester `notes`). Relay `Open questions` and deviations before continuing.

## Step 6 — Tests

Derive `scope_paths.tester` from touched modules + profile test patterns; dispatch `deliver-tester` (`mode: "red"` or `"standard"`). Returns `B/U → test` traceability matrix + mechanical hygiene fixes (and red-failure evidence when `mode == "red"`).

## Step 7 — Green loop

Run profile build + test commands from orchestrator (max 3 cycles, increment `cycles.green_loop`). Test contradicts contract → `deliver-tester`; else → `deliver-implementer`. Never let tester fix product code or implementer weaken tests. Not green after 3 → notify (`cycle-limit`), stop, report evidence + suspicion. Check profile coverage gate if configured; below threshold → one `deliver-tester` dispatch before Step 8.

## Step 8 — Code review & Gate B

Mandatory on all routes. Mark untracked in-scope files with `git add -N` before diffing/snapshotting.
- **`light`/`minor`:** 1 `deliver-correctness-reviewer` (`review_scope: "combined"`) → `review-<c>.json`.
- **`major`:** `deliver-code-reviewer` + `deliver-correctness-reviewer` (`review_scope: "correctness-only"`) in parallel → merge via `<plugin_root>/bin/merge-review-reports.sh <worktree>/.agents/deliver/reports/review-<c>.json <code-rpt> <corr-rpt>`.

Record report paths in `state.json`; route `BLOCKER`/`MAJOR` by `issue.owner` (direct fix on `light`; subagents on `minor`/`major`) and re-run Step 7.

**User gate B.** Set `gates.gate_b = "waiting"`, notify (`gate-b`), present `git diff --stat <base>`, test results, `B/U → test` matrix (highlighting uncovered items), merged JSON summary (`verdict`, `severity`/`owner`/`source`/`confidence`, `MINOR`s), and child deviations. Exit only on explicit approval (`gates.gate_b = "approved"`). Approved contract deviations append a dated row to `Decisions` (and update `committed_spec_path` if set) in the same push.

## Step 9 — Commit, MR/PR, pipeline watch

1. Copy `committed_spec_path` if set; commit per repo convention (never `.agents/deliver/`). Push and open MR (`glab mr create`) or PR (`gh pr create`) with ticket, spec summary/link, and review verdict.
2. Report URL and run `<plugin_root>/bin/watch-pipeline.sh <gitlab|github> <id>` in background:
   - `success` → set `"done": true` (then delete `progress.json` + `state.json`); on **GitHub** (Claude Code), suggest `/steward` in one line (never invoke it yourself; omit on GitLab).
   - `failed` → inspect failed jobs (`glab api` / `glab ci trace`; `gh run view --log-failed`); fix **mechanical** issues only, push 1 follow-up, re-watch; non-mechanical/`manual` → notify (`pipeline-failed`) and report trace. `timeout` → re-arm if still running.

## Notifications, State & Abort

- **Notifications** on 4 events (`gate-a`, `gate-b`, `cycle-limit`, `pipeline-failed`; format `deliver [<ticket>]: … — ждёт тебя`, ≤ 180 chars): Claude Code → `PushNotification` (`status: "proactive"`); other hosts → `<plugin_root>/bin/notify-gate.sh <event> "<ticket>" "<detail>"`.
- **State:** on every transition/turn end, update `progress.json` (`{"flow":"deliver <ticket>","session_id":"<$DELIVER_SESSION_ID>","steps":[...],"current":1,"note":"..."}`) via Bash + `state.json` (`schemas/flow-state.schema.json`). Omit `"done"` until pipeline `success` (or watch stops). Log `[<cur>/<total>] <step>: <note>`. Delete both on completion/abort.
- **Abort:** delete `progress.json` + `state.json`, report worktree path + branch, and remove only after explicit confirmation (`ExitWorktree` or `git worktree remove` + `git branch -D`; warn on uncommitted changes first).
