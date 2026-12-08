---
name: deliver
description: End-to-end delivery of one ticket or task in any git repo — worktree, spec with review loop, implementation, tests, green loop, code review, MR/PR with pipeline watch. Supports /deliver resume. Defers to the repo's own deliver skill when one exists.
argument-hint: "[ticket-id or task description | resume]"
---

# Deliver Skill

Use this skill when the user hands over a ticket (with or without a usable
description) or a bare task and wants it delivered end to end: spec first,
then code, then tests, then MR/PR. Also handles `/deliver resume`.

**Repo override first.** If the repository root has
`.agents/skills/deliver/SKILL.md` or `.claude/skills/deliver/SKILL.md`, read
that file and follow it instead of this one — the repo version knows its
stack, roles and tracker. Do not mix the two.

The flow has two **user gates** where the workflow must stop and wait for
explicit user review. Never skip or auto-advance past a gate.

**Worktree isolation.** Every edit happens in a dedicated git worktree created
in Step 1 (`.agents/worktrees/<branch with / → +>`), never in the main
checkout (Steps 0–1 are read-only on main, `info/exclude` aside). On hosts
with `PreToolUse` hooks (Claude Code), writing `session_id` to `progress.json`
enables automatic main-checkout write blocking. On all hosts, verify
`git status --short` in both the worktree and main checkout after each
dispatch.

Roles: `deliver-spec-reviewer`, `deliver-implementer`, `deliver-tester`,
`deliver-code-reviewer`, `deliver-correctness-reviewer` (role contracts live
in `agents/deliver-<role>.md`).

## Resume (`/deliver resume`)

If the argument starts with `resume` (optionally followed by a worktree or
branch name):

1. Look for `.agents/deliver/state.json` in the current worktree; otherwise
   scan `git worktree list --porcelain` for worktrees containing
   `.agents/deliver/state.json`. If several exist and none was named, ask the
   user which one to resume. If none exist, report and stop.
2. Enter the worktree (use the host's worktree tool such as `EnterWorktree` if
   available, otherwise run all commands in that directory and use absolute
   paths).
3. Read `.agents/deliver/state.json`, `.agents/deliver/profile.md`, all
   `spec_paths`, and the latest report(s) in `reports`.
4. Immediately rewrite `.agents/deliver/progress.json` (refreshing
   `session_id` from `$DELIVER_SESSION_ID` when set).
5. Print a short resume summary (ticket, branch, class, current step, cycle
   counts, gate statuses, open questions) and continue directly at
   `current_step` without repeating intake.

## Delegation

Dispatch roles using the host agent's native subagent mechanism — NEVER
substitute generic personas (`general-purpose`, `Explore`, `Plan`, …) that
bypass the role contracts:

- **Claude Code:** `Agent` tool with `subagent_type` = `deliver:deliver-<role>`.
- **Antigravity:** `invoke_subagent` with `TypeName` = `deliver-<role>`.
- **Codex / Kimi Code / other hosts:** spawn a subagent initialized with
  `agents/deliver-<role>.md` if subagents are available; otherwise play the
  role inline by reading `agents/deliver-<role>.md` in full and following its
  instructions in order.

- Every brief is **self-contained** — the child sees nothing else. Include the
  **absolute** worktree path, `profile_path`, every other path as an absolute
  path inside the worktree, the done condition, and constraints. Never pass
  relative paths.
- After each child returns, check `git status --short` in both the worktree
  and the main checkout (catches Bash writes the hook does not intercept). If
  a child wrote into the main checkout, move its files into the worktree and
  clean only those files in the main checkout before continuing.
- Brief keys: `profile_path`, `spec_paths`, `scope_paths`, `report_path`
  (reviewers, `.json`), `diff_base` (code/correctness reviewers), `mode` &
  `template_path` (spec reviewer; `mode: "red"` for tests-first tester),
  optional `tests_readonly` & `test_paths` (implementer), optional
  `prior_report_path` & `prior_snapshot_path` (delta review on cycle ≥ 2),
  optional `confirmation_pass` (`true` on Opus confirmation pass), and
  optional `notes` for context and decisions.
- Concurrency: writers (`implementer`, `tester`) are strictly sequential —
  never dispatch two writers in parallel. Read-only reviewers in Step 8
  (`deliver-code-reviewer` and `deliver-correctness-reviewer`) run **in
  parallel**.
- **Reviewer model tiering:**
  - `major` class: use Opus for all review cycles (`model: "opus"` on Claude
    Code `Agent`, `Model: "pro"` on Antigravity; host default on Codex/Kimi).
  - `minor` / `patch` class: use Sonnet (`model: "sonnet"` on Claude Code,
    `Model: "flash"` on Antigravity) for review cycles. Once Sonnet returns
    `NO_OBJECTIONS`, run **one** Opus confirmation pass (`confirmation_pass:
    true`, `prior_report_path` = Sonnet's report). Opus only reopens the
    loop on `BLOCKER`/`MAJOR` (any `MINOR` stays listed without reopening);
    if reopened, continue under delta-review rules.
  - Non-reviewer roles (`implementer`, `tester`) keep their role file's
    frontmatter model unless the user asks otherwise.
- **Children never assume.** Relay a child's open questions to the user and
  wait for answers before dispatching the next role.

## Step 0 — Intake and repo profile

Inputs: optional ticket id, optional task description.

1. **Ticket.** Unless one was given, ask whether a tracker ticket exists. If
   yes, fetch its summary through the tracker MCP when connected (e.g.
   `XTracker`); otherwise ask the user to paste the description. If the user
   says there is no ticket, offer to create one — only in a queue the repo
   docs name or the user names; never guess a queue. No ticket and none
   wanted → the repo's no-ticket convention (e.g. `NO_TICKET`).
2. If neither ticket nor description is enough to name the task, ask now —
   do not guess scope.
3. **Repo profile.** Discover, never invent:

   | Item | Where to look |
   |---|---|
   | Base branch | repo docs; `git symbolic-ref --short refs/remotes/origin/HEAD` |
   | Rules and conventions | `AGENTS.md`, `CLAUDE.md` (root and nested in affected dirs), `.claude/rules/`, `CONTRIBUTING.md`, `.specify/memory/constitution.md` |
   | Build / test / lint / format / typecheck commands per affected module | repo docs, `Makefile`, `package.json` scripts, `go.mod`/`go.work`, `pyproject.toml`, `Cargo.toml`; CI config (`.gitlab-ci.yml`, `.github/workflows/`) is ground truth for what the pipeline runs |
   | Test file patterns, coverage gate | repo docs, CI config, existing tests |
   | Commit and branch convention | repo docs; else the style of `git log --oneline -20` |
   | Spec workflow | a repo spec skill (`.claude/skills/*spec*`), spec-kit (`.specify/`), a specs dir described in the docs; none → lightweight spec (Step 3) |
   | Spec archive dir | docs/ADR/specs directory named in repo docs where committed specs live (used for `major` and opted-in `minor`); if missing and needed, ask on intake — never guess |
   | Code navigation | whether `ast-index` is initialized (`ast-index` skills/index) and whether an `LSP` plugin is available for the repo's language |
   | Forge | `git remote get-url origin` → GitLab (`glab`, read the `glab` skill) or GitHub (`gh`); confirm the CLI is installed (`command -v glab` / `command -v gh`) — a missing CLI is an open question now, not a surprise in Step 9 |

   A command the repo does not document and CI does not run is an open
   question for the user, not a guess. If `Spec archive dir` exists, search
   it for prior specs matching the ticket prefix or feature slug and cite
   their `Decisions` in the intake block.
4. Derive the branch name from the repo convention; with a ticket and no
   convention, `feature/<ticket-id-lowercase>`.
5. Show one intake block — ticket, description, branch, base, the profile
   summary, prior spec `Decisions` (if any), open questions — for the user
   to correct (or override route) before anything is created.

## Step 1 — Worktree

1. Make sure `.agents/worktrees/` and `.agents/deliver/` are ignored: for
   each, `git check-ignore -q <path>` or append it to
   `$(git rev-parse --git-common-dir)/info/exclude` — local only, never edit
   the repo's `.gitignore` for this.
2. Refresh the base first (`git fetch origin <base>`), then create the
   worktree with the real branch name from the remote-tracking base:
   `git worktree add .agents/worktrees/<branch with / → +> -b <branch> origin/<base>`.
   Enter it with the host's worktree tool (e.g. `EnterWorktree`) if available,
   otherwise run everything with that directory as the working directory.
3. Write the profile to `.agents/deliver/profile.md` in the worktree —
   children read it from there.
4. Write initial `.agents/deliver/progress.json` (including `"session_id"`
   from `$DELIVER_SESSION_ID` when set) and `.agents/deliver/state.json`.
5. Verify the switch: `git rev-parse --show-toplevel` prints the worktree
   path and `git branch --show-current` prints the new branch. Report path,
   branch and base. All subsequent steps, including commit and push in
   Step 9, run inside the worktree.

## Step 2 — Classify & choose route

Announce **class** (`major` / `minor` / `patch`) and **route**
(`prototype-first` / `spec` / `contract-first` / `light`) with a one-line
rationale (route is chosen by type of uncertainty, not size; ask only when
genuinely ambiguous; user may override on intake):

| Route | When | Path |
|---|---|---|
| `prototype-first` | unclear "what": UX, new area, feasibility doubt | disposable spike in worktree (suggest `/prototype` for UI variants) → user preview gate → discard/revert spike (never committed to final branch) → short spec from learnings (or abort) → continue as `spec` |
| `spec` | "what" is clear, contracts touched (`major`/`minor`) | spec draft → spec review → Gate A → (`tests-first` or `code-first`) → green loop → code review → Gate B → MR/PR |
| `contract-first` | system boundary changes (API, OpenAPI/proto/schema, public interface) | draft & approve contract artifact at Gate A first → short behaviour spec over approved contract → continue as `spec` |
| `light` | "what" is clear, small change (`patch`) | streamlined path (intake plan → implement/tests → green loop → code review → Gate B → MR/PR) |

Class table: `Major` = new contracts, changed guarantees, cross-module/service
effects; `Minor` = contract-preserving capability; `Patch` = fix touching no
contract (ask whether to skip spec review loop if using a spec).

Record `class` and `route` in `state.json`, and build `progress.json` `steps`
via `bin/route-steps.sh <route> [spec_order]`. Gate B is mandatory on every
route.

## Step 3 — Draft the spec

With a repo spec workflow: follow it (its skill, its commands, its
locations). Surface open questions to the user **before** drafting.

Without one: draft `.agents/deliver/spec.md` in the worktree from the
template `templates/spec.md` (alongside this `SKILL.md`) — read it, keep every
section in that order, use EARS format (`WHEN … THE SYSTEM SHALL …`) for
`Behaviour` and `Unchanged`, and replace all placeholder text. `.agents/deliver/`
is never committed; its summary goes into the MR/PR description.

**Spec-anchored exception (`major` / opted-in `minor`):** for `major` (and
`minor` when requested by the user) without a repo spec workflow, record
`committed_spec_path = <Spec archive dir>/<ticket-or-slug>.md` in `state.json`
(ask for the directory on intake if undocumented — never guess); it will be
copied and committed with the code in Step 9. Record `spec_mode` and
`spec_paths` in `state.json`.

## Step 4 — Spec review loop (subagent)

Max 3 cycles; each dispatch increments `cycles.spec_review` in `state.json`.
Apply reviewer model tiering (`major` → Opus; `minor`/`patch` → Sonnet, then
one Opus confirmation pass on `NO_OBJECTIONS`).

1. Dispatch `deliver-spec-reviewer` (per Delegation) with `profile_path`,
   `spec_paths`, `mode` = `repo-workflow` | `lightweight`, `template_path`
   (when lightweight), `report_path` =
   `<worktree>/.agents/deliver/reports/spec-review-<cycle>.json`, and on
   cycle ≥ 2 `prior_report_path` + `prior_snapshot_path`.
2. Validate the JSON report (`bin/validate-review-json.sh <report_path>` on
   hosts without `SubagentStop` hooks) and read it directly (do not parse
   prose). Append its path to `reports.spec_review` in `state.json`.
3. On `verdict == "NO_OBJECTIONS"`: if `class` is `minor`/`patch` and this
   was a Sonnet pass, run one Opus confirmation pass (`confirmation_pass:
   true`, `prior_report_path` = current report, `report_path` =
   `spec-review-<cycle>-opus.json`); exit on `NO_OBJECTIONS` (remaining
   `MINOR`s may stay).
4. On `verdict == "OBJECTIONS"`, save a snapshot of the reviewed spec
   (`<worktree>/.agents/deliver/reports/spec-snapshot-<cycle>.md`), fix every
   `BLOCKER`/`MAJOR` issue (owner `orchestrator`), and dispatch the next
   delta-review cycle.
5. After 3 cycles without `NO_OBJECTIONS`, notify (`cycle-limit`) and stop,
   bringing the remaining issues from the JSON report to the user: keep
   iterating, relax the draft, or go to Gate A with objections.

**User gate A.** Set `gates.gate_a = "waiting"` in `state.json`. Send a
`gate-a` notification (see Notifications). Present the spec paths and a
concise summary built from the final JSON report (`verdict`, counts,
remaining `MINOR`s). Wait. Apply feedback, re-run the loop after edits,
return to the gate. Exit only on explicit approval (`gates.gate_a =
"approved"`).

**Order inside `spec` (`code-first` vs `tests-first`):** when the approved
spec fixes concrete interfaces (signatures, endpoints, schemas in `Code impact`
and `Behaviour`), set `spec_order = "tests-first"` in `state.json`, refresh
`progress.json` `steps` via `bin/route-steps.sh <route> tests-first`, and run
**Step 6 (`deliver-tester`, `mode: "red"`) BEFORE Step 5 (`deliver-implementer`,
`tests_readonly: true`, `test_paths` = tester's files)** — verifying new tests
fail for the right reason before dispatching the implementer. Otherwise set
`spec_order = "code-first"` and run Step 5 → Step 6.

## Step 5 — Implementation (subagent, no tests)

Derive `scope_paths.implementer` from the spec's Code impact and record it in
`state.json`. Dispatch `deliver-implementer` (per Delegation) with
`profile_path`, `spec_paths`, `scope_paths`, and (when `spec_order ==
"tests-first"`) `tests_readonly: true` + `test_paths`.

After it returns:

1. **Scope discipline**: `git status --short` and `git diff --stat <base>` —
   every changed or new file is inside `scope_paths` and traces to a spec
   item. One exception: test files the implementer listed under *Test call
   sites updated* (compile fixes after renames or signature changes) stay, are
   recorded in `scope_paths.test_call_sites`, and are named in the tester's
   `notes` for review. Everything else is reverted (`git checkout --` for
   tracked files, `git clean -f --` for untracked ones) and re-listed in the
   next dispatch's `notes`, or kept only with user approval.
2. Relay open questions (record in `state.json`) and wait before Step 6.
3. Spec deviations go to the next gate — never silently.

## Step 6 — Tests (subagent)

Derive `scope_paths.tester` = test locations for the spec's Code impact
(existing test files of touched modules plus directories/patterns from the
profile for new tests) and record it in `state.json`. Dispatch
`deliver-tester` (per Delegation) with `profile_path`, `spec_paths`,
`scope_paths`, and `mode: "red"` (if `spec_order == "tests-first"`) or
`"standard"`.
It returns a `B/U → test` traceability matrix and runs the repo's mechanical
hygiene checks from the profile, listing those fixes.

## Step 7 — Green loop

Run the profile's build and test commands for every affected module from the
orchestrator (not the children). On failure:

- a test contradicting the behaviour contracts → the **test is wrong** →
  dispatch `deliver-tester` with the contract cited;
- otherwise → the **code is wrong** → dispatch `deliver-implementer`
  with the failure evidence. Never let the tester fix product code, never let
  the implementer weaken a test.

Max 3 fix cycles (increment `cycles.green_loop` in `state.json`), one line per
cycle (what failed → who was dispatched). Not green after 3 → notify
(`cycle-limit`), stop, and report the evidence, who was blamed each time,
and your suspicion (flaky test, environment, design problem).

If the profile names a coverage gate, run the repo's coverage command for
the touched packages after green and compare with the gate's threshold (the
CI command and threshold are in the profile). Below the gate → one
`deliver-tester` dispatch with the uncovered lines before review. Do
not reconstruct base coverage with a second checkout; only the gate matters.

## Step 8 — Code review loop (subagent)

Mandatory for every change, patches included — the orchestrator does not
self-certify compliance. Max 3 cycles; increment `cycles.code_review` in
`state.json` on each cycle. Apply reviewer model tiering (`major` → Opus;
`minor`/`patch` → Sonnet, then one Opus confirmation pass on
`NO_OBJECTIONS`).

1. Dispatch `deliver-code-reviewer` (`report_path` =
   `<worktree>/.agents/deliver/reports/code-review-<cycle>.json`) and
   `deliver-correctness-reviewer` (`report_path` =
   `<worktree>/.agents/deliver/reports/correctness-review-<cycle>.json`) **in
   parallel**, each with `profile_path`, `diff_base`, `spec_paths`,
   `scope_paths` = the **union** of `scope_paths.implementer`,
   `scope_paths.tester`, and `scope_paths.test_call_sites`, and on cycle ≥ 2
   `prior_report_path` + `prior_snapshot_path`.
2. Merge and validate both reports into one unified report:
   `bin/merge-review-reports.sh <worktree>/.agents/deliver/reports/review-<cycle>.json <code-report> <correctness-report>`.
   Append paths to `reports.code_review`, `reports.correctness_review`, and
   `reports.merged_review` in `state.json`.
3. On merged `verdict == "NO_OBJECTIONS"`: if `class` is `minor`/`patch` and
   this was a Sonnet cycle, run one parallel Opus confirmation pass
   (`confirmation_pass: true`, `prior_report_path` = merged Sonnet report,
   merging into `review-<cycle>-opus.json`); exit on `NO_OBJECTIONS`.
4. Otherwise (`verdict == "OBJECTIONS"`), save a diff snapshot
   (`git diff <diff_base> > <worktree>/.agents/deliver/reports/diff-snapshot-<cycle>.patch`),
   and route `BLOCKER`/`MAJOR` issues from the merged report strictly by
   `issue.owner`:
   - `owner == "implementer"` → `deliver-implementer` with the issue's
     `location`, `rule`, `summary`, and `fix`;
   - `owner == "tester"` → `deliver-tester`;
   - `owner == "orchestrator"` → handle directly or escalate to the user.
   Re-run Step 7 after each round, then dispatch the next delta-review cycle.
5. After 3 cycles without `NO_OBJECTIONS`, notify (`cycle-limit`) and stop,
   bringing the remaining JSON issues to the user with your recommendation.

**User gate B.** Set `gates.gate_b = "waiting"` in `state.json`. Send a
`gate-b` notification (see Notifications). Present `git diff --stat <base>`,
test results, `deliver-tester`'s **`B/U → test` traceability matrix** (explicitly
highlighting any uncovered `B*`/`U*` entries), a unified summary built from the
final merged JSON report (`verdict`, issues by `severity`/`owner`/`source`/
`confidence`, remaining `MINOR`s), and deviations recorded by the children.
Wait. Apply feedback (re-enter Step 5/6/7/8 as needed), return to the gate.
Exit only on explicit approval (`gates.gate_b = "approved"`). An approved
**contract deviation** updates the spec in the same push (a new dated row in
Decisions, never a silent rewrite — and updates `committed_spec_path` if set).

## Step 9 — Commit, MR/PR, pipeline watch

1. If `committed_spec_path` is set in `state.json`, copy the approved spec
   there and stage it with the code. Commit per the repo convention. Never
   commit `.agents/deliver/`.
2. Push and open the MR (`glab mr create`) or PR (`gh pr create`): title =
   first commit subject; description links the ticket, the spec (or its
   summary for a lightweight spec) and states the review verdict.
3. Report the URL, then watch the pipeline yourself — never end the turn
   with only a command for the user to run. Use Bash with
   `run_in_background` (one notification on a terminal status):

   GitLab, from inside the worktree:

   ```sh
   s=""
   for _ in $(seq 1 120); do
     s=$(glab api "projects/:fullpath/merge_requests/<iid>/pipelines" 2>/dev/null \
       | jq -r '.[0] // empty | "\(.id) \(.status) \(.web_url)"') || true
     case "$s" in *" success "*|*" failed "*|*" canceled "*|*" skipped "*|*" manual "*) echo "$s"; exit 0 ;; esac
     sleep 60
   done
   echo "timeout: $s"
   ```

   GitHub: `gh pr checks <number> --watch --interval 60`.

   On the result: success → done; if the forge is **GitHub** (and running in
   Claude Code), append a one-line hint to the final report: *"Run `/steward`
   if you want Claude to watch this PR for review comments, conflicts, and CI
   re-runs."* (never attempt to invoke `/steward` yourself; omit on GitLab).
   Failed → fetch the failed jobs
   (`glab api "projects/:fullpath/pipelines/<id>/jobs?scope[]=failed"`,
   `glab ci trace <job-id>`; `gh run view <id> --log-failed`), fix only
   **mechanical** failures (manifest tidy, formatting) with the repo's own
   commands, push one follow-up commit, watch again. Anything non-mechanical
   or `manual` → notify (`pipeline-failed`) and report the job and its trace
   to the user. Timeout → re-arm while the pipeline is still running.

## Notifications

Send a dedicated user-attention alert (distinguishable from generic `Stop`
hooks) on exactly 4 events: **Gate A** (`gate-a`), **Gate B** (`gate-b`),
**stop after 3 failed cycles** (`cycle-limit`), and **failed/manual pipeline**
(`pipeline-failed`). Keep messages ≤ 180 chars using the format
`"deliver [<ticket>]: … — ждёт тебя"`:

- **Claude Code:** call the built-in `PushNotification` tool with
  `message: "<formatted>"` and `status: "proactive"`.
- **Other hosts (or when `PushNotification` is unavailable):** run
  `bin/notify-gate.sh <gate-a|gate-b|cycle-limit|pipeline-failed> "<ticket>" "<detail>"`.

## Status reporting and state

On every step transition (and before ending any turn inside the flow), update
both `.agents/deliver/progress.json` and `.agents/deliver/state.json` in the
worktree. Statusline reads only `progress.json`; `/deliver resume` reads
`state.json`.

`progress.json`:

```json
{
  "flow": "deliver QBACK-1234 — understock email",
  "session_id": "<$DELIVER_SESSION_ID>",
  "steps": ["intake", "worktree", "classify", "spec draft", "spec review", "your review", "implement", "tests", "green loop", "code review", "your review", "mr"],
  "current": 4,
  "note": "drafting spec"
}
```

- `current` is 1-based; set `"done": true` when the MR/PR is created;
- delete `progress.json` and `state.json` when the flow ends or is aborted;
- keep `note` short — it is a single status line.

`state.json` (conforms to `schemas/flow-state.schema.json`): stores `version`,
`ticket`, `description`, `branch`, `base`, `diff_base`, `worktree`, `class`,
`route`, `spec_order`, `committed_spec_path`, `current_step`, `cycles`
(`spec_review`, `green_loop`, `code_review`), `spec_mode`, `spec_paths`,
`scope_paths` (`implementer`, `tester`, `test_call_sites`), `reports`
(`spec_review`, `code_review`, `correctness_review`, `merged_review`), `gates`
(`gate_a`, `gate_b`), and `open_questions`.

Build `progress.json` `steps` dynamically from `bin/route-steps.sh <route> <spec_order>`,
and keep a one-line-per-step log in chat using the same 1-based index and label
(`[3/12] classify: minor (spec) — contract-preserving addition`).

## Abort

When the user stops the flow before the MR/PR: delete `progress.json` and
`state.json`, report the worktree path and branch, and ask whether to keep or
remove them. Remove only on an explicit answer — `ExitWorktree` with
`action: remove` if the session entered via `EnterWorktree`, otherwise
`git worktree remove <path>` and `git branch -D <branch>` from the main
checkout. Never remove a worktree with uncommitted changes without naming
them first.
