# Deliver engine v2 · operator guide

The engine is opt-in. The default for new work remains the
[legacy workflow](legacy-workflow.md). Run on macOS or Linux with Git, Bash,
jq and Python 3.9+. Use a trusted plugin installation outside the project
being edited. Set `D` to the absolute path of its `bin/deliver-engine`.
Run intake advice at the repository root and flow commands at the linked worktree root. The plugin
still defers to the project's own deliver skill when one exists.

## Review reports

The engine validates each reviewer report in Python before checking its flow,
revision, hashes and reviewer identity. Invalid reports leave the flow at the
review step. The portable Bash validator remains available for hooks and
standalone checks. For major reviews the engine merges the verified documents
in memory and atomically writes the merged report. The compatibility command
`bin/merge-review-reports.sh` uses the same Python module. Keep `lib/` beside
`bin/` when installing the tools.
The engine requires a single UTF-8 JSON document with finite numbers and
valid Unicode. Keep Bash and jq installed for linting, hooks and compatibility diagnostics.

## Route advice

Before confirming a new task, choose a tentative class and route under existing
rules. From the repository root run this read-only command with the planned
scope. Show the tentative choice, recommendation, matched paths and reasons
in the intake message. Summarize them in the user's language. Never apply the
result automatically or use it to bypass checks. No workflow state is needed.

```sh
"$D" recommend-route --class patch --route light --paths src/auth/session.py \
  --lines 2 --risk none --coverage adequate --requirements clear
```

This example returns `current=patch/light`, `recommended=minor/spec` and
`auth` in `reasons`. The two-line change touches authentication. Explain that
the proposed spec requires Gate A. Keep the existing choice unless the user
changes it. A recommendation has no effect on reviewer count, test order,
Gate B, publication or any running flow.

- Give unique repo-relative file paths including old and new names for moves.
  Estimate additions plus deletions in `--lines`. The command does not inspect
  a diff or infer the task from the working tree.
- Repeat `--risk` for known `public-api`, `migration`, `auth`, `payments`,
  `infrastructure` or `new-boundary` changes. Use `none` only after checking.
  Path hints such as auth, billing, migrations, openapi and CI workflow files
  supplement explicit risks. Confirm contract changes explicitly. A path
  alone does not establish a new system boundary.
- Use `--coverage adequate` for relevant regression coverage, `weak` for
  known gaps, `n/a` for prose only. Use `--requirements clear`, `unclear`
  for ambiguous behavior or `exploratory` for unresolved UX or feasibility.
  Leave unknown inputs out. When `insufficient_data` is true, keep the current
  checks and explain the missing fields or conflicting routes.
- For light, propose minor/spec on a risk signal, weak coverage, unclear
  behavior or an estimated change of at least 300 lines or 10 files.
  These are provisional heuristics. Size and generic path keywords alone
  do not escalate prose-only changes (.md, .rst, .txt under docs/ or named
  README, CHANGELOG or CONTRIBUTING). Explicit risks and sensitive paths
  still apply. Never downgrade an existing spec to light.
- Exploratory work suggests prototype-first, retaining major where applicable.
  A new boundary suggests major/contract-first. When both apply, resolve the
  conflict at intake and preserve current checks until then.

The optional [repository profile](#repository-profile) supplies
`sensitive_paths`. Literal paths include descendants. Patterns use case-sensitive
Python fnmatch on the entire relative path, so * can span directories.
Advice never executes commands. An unreadable or invalid profile yields
`unknown_profile`. Verify scope manually when information is incomplete.

## Repository profile

Put optional defaults in a tracked `.deliver.yaml` at the repository root.
The [schema](../schemas/repository-profile.schema.json) describes the accepted
fields. Use a UTF-8 JSON object or this limited YAML form (64 KiB maximum).

```yaml
base: main
forge: github
route: light
sensitive_paths:
  - "lib/tenant/**"
  - docs/policy.md
required_checks: ["unit", "security"]
local_checks:
  - id: build
    argv: ["make", "build"]
    required: true
  - id: test
    argv: ["python3", "-B", "-m", "unittest", "discover"]
    required: true
  - id: lint
    argv: ["ruff", "check", "src"]
    required: false
```

Use two spaces per level, one field per line, full-line comments, lower-case
booleans and JSON arrays for arguments. Simple lists also support block
items. For compatibility with 2.7, `sensitive_paths` also accepts list
items without indentation. Paths containing NUL or only whitespace are invalid.
Quote strings with spaces or special characters using JSON syntax.
Tags, anchors, aliases, duplicate keys, symlinks and unknown fields fail
intake. Secrets belong outside command arguments and files shown to operators.

- Explicit task flags override project `--base`, `--route` and `--forge`
  defaults. Confirm the route at intake. Pass the class for non-light routes.
  The task still owns scopes, test order, budgets and publication decisions.
- Use [named local checks](operations.md#named-local-checks) in either file.
  Each file expands legacy build, test and coverage arrays first. A task
  record replaces the entire project record with the same ID in its original
  position. New task IDs follow in task order. Duplicate IDs within one file
  fail validation. The final plan needs exactly one required test.
- Required CI checks combine the project, task and base revision's
  `.github/deliver.json`. An empty task list cannot remove a requirement.

After preparing a task config with at least the product and test paths, run
the following at the linked worktree root. Pass the same overrides to each
command. The preview also works from the main repository root.

```sh
cfg=.agents/deliver/config.json
"$D" profile --config "$cfg"
# Only when approval is required, the operator runs this in a terminal.
"$D" profile --config "$cfg" --approve
"$D" init --config "$cfg"
```

The read-only preview shows the resolved settings, each source, ordered
argument arrays and `approval`. When the project supplies commands, the
operator reviews the entire merged plan, including referenced scripts, and
types the displayed challenge. The engine records only the latest plan digest
under `~/.config/deliver/profiles/`, scoped to the clone's common Git
directory. Linked worktrees share approval. A different clone, command ID,
argument, order or required flag needs a fresh confirmation. The digest covers
the invocation, not script contents. Review changes to scripts separately.

Enforced `init` resolves the files again and refuses an unapproved command
plan. Shadow simulations cannot approve or execute these commands. Existing
flows keep their saved settings and normal workspace drift checks. Use a new
flow to adopt a new plan. Migration uses the explicit task configuration.
With no project commands the usual task-level intake confirmation applies.

## Start and roll back

Run `"$D" set-default enforce` to select v2 for this user, or
`"$D" set-default legacy` to roll back new work. The preference is stored in
`~/.config/deliver/engine-mode.json`. The `DELIVER_ENGINE` environment variable
overrides that preference for new tasks in a single host. The CLI
`mode` reports the effective choice. A v2 worktree stays on v2 regardless
of that environment change. Keep the compatible installation until all
active flows have completed. Invoking `init` directly explicitly creates
a v2 flow. It never replaces existing state.

After user intake, fetch the base, create a clean linked worktree and
ignore .agents/deliver and worktree directories through the common Git
info/exclude file. Store the human-readable profile and confirmed light
plan in .agents/deliver/profile.md and .agents/deliver/plan.md. Example
.agents/deliver/config.json for a Python bug fix:

```json
{
  "product": ["src/slug.py"],
  "tests": ["tests/test_slug.py"],
  "build": ["python3", "-m", "py_compile", "src/slug.py"],
  "test": ["python3", "-B", "tests/test_slug.py"],
  "coverage": ["python3", "measure.py"],
  "expected_failure": "hello---world",
  "timeout": 600,
  "auto_publish": true,
  "labels": [],
  "message": "fix: normalize repeated spaces"
}
```

Use actual agreed commands for the repo. Each command is an argument array
and executes with the caller's permissions. Do not copy untrusted commands
or place credentials into the profile. Test is required. Omit build or coverage
only when the project has no such check. See [named checks](operations.md#named-local-checks) for lint, type checks and optional commands.
Coverage must exit nonzero below
threshold. Build products and caches must be ignored or external. The example
uses a single Python script ending in an assertion with `hello---world` in
its failure message. For suites, configure a [target and report](operations.md#regression-evidence)
before starting a tests-first flow.

Product and test scopes are exact paths or directories relative to this
worktree. Declare test files or subdirectories inside a product directory explicitly.
For example, `product=["src"]` and `tests=["src/tests", "src/test_app.py"]`
reserve both test paths for the tester. The implementer can edit `src/app.py`
and `src/tests_extra.py`. Directory boundaries matter.

A test root equal to or containing a product root is ambiguous. For example,
`tests=["src"]` with `product=["src/app.py"]` fails with
`scope_conflict:product=src/app.py,tests=src`. Narrow the test scope before
`init`. For older flows, writer handoffs and changes at `red`, `tests` and
`implement` also reject the conflict. Preserve pending edits and start a new
flow with corrected scopes. Do not edit the stored state to change permissions.

Manifests and lockfiles follow their configured paths. Include shared dependency
files in `product` when needed. A tester may update a test fixture's dependencies
inside `tests` only. Check the files a dependency command will rewrite before
running it. The engine validates changes after edits and does not undo them.

For non-light workflows `specs` is an array of files defaulting to
`[".agents/deliver/spec.md"]`. For major projects with an archive, use the
final repository spec path from the start. Use `spec_mode` of `lightweight`
(default) or `repo-workflow`. Contract-first also requires `contracts` listing
the actual interface files. Scope, class, base and order are fixed at intake.

```sh
"$D" init --base main --diff-base origin/main --forge github --host codex \
  --route light --class patch --order tests-first --config .agents/deliver/config.json
"$D" next
"$D" preflight
```

Base is the destination branch. The engine resolves diff-base to an immutable
commit. Host values include claude, antigravity, codex and kimi-code. Use
`--data-class fixture` or `--data-class eval` for non-live runs.

## Task budget

Set any agreed positive limits in the config before `init`. Omit
`task_budget` to keep the default workflow.

```json
{"task_budget":{"seconds":3600,"review_cycles":4,"tokens":1800000,"cost_usd":25}}
```

- `seconds` measures wall time from the first v2 journal entry, including
  waits and time between sessions. `review_cycles` adds completed spec and
  code review rounds, including successful ones. Parallel reviewers count as
  one round. The existing consecutive failure rule still applies.
- `tokens` counts host input (including cache once) plus output. Reasoning
  is part of output. `cost_usd` requires reported USD amounts for every
  selected response. Context estimates and `--used` cannot supply either.
- The engine checks before starting work, including worker handoff, checks,
  publication and each CI poll. A running model call or command can finish
  above the limit. Set the stop threshold low enough to cover that margin.

For tokens or cost, the operator or host must maintain a private cumulative
`.agents/deliver/budget-usage.json` in the linked worktree. Replace this
example with real values after `init`, then refresh before dispatch.

```json
{
  "flow_id": "flow-from-init",
  "measured_at": "2026-01-02T12:00:00Z",
  "turns": {"session-id": ["root-turn-id"]},
  "rollouts": ["/private/main.jsonl", "/private/child.jsonl", "/private/guardian.jsonl"],
  "cost_usd": {"response-1": 0.02, "response-2": 0.01, "response-3": 0.001}
}
```

Use a dedicated session and list only the task's root turns. Include all
Codex rollout files for those turns, including nested workers and automatic
reviews. Relative paths resolve beside the manifest. Each turn needs a main
`token_usage_record` after flow start. Records outside the selected turns
are ignored. After changing sessions, run `resume` and add the new session
and turns alongside the old ones. Every bound session must be represented,
even when its usage was only previewed. If `missing_session` appears, restore
the previous turns and rollouts and run `resume` again. Repeated response IDs count once.
The engine cannot discover omitted sources or verify host prices. It never
scans other sessions. Omit the price map when only tokens are available.

Use an actual UTC measurement time within the last five minutes.
Missing, stale, conflicting or reduced readings pause work when required.
`next`, `status` and `preflight` preview live usage without writing state. `resume` and
work admission persist verified totals and hashed response identities.
When `unavailable` lists a meter, any displayed previous value is historical.
Check `usage_issue`, `measured_at`, `actors` and `reached` in `task_budget`.

At or above any limit, stop and ask the operator whether to raise the
limit or abort. Restore missing readings before retrying. To raise limits,
the operator runs the following command and confirms the displayed values
in a terminal. Supply higher absolute totals only for existing limits.

```sh
"$D" extend-budget --flow "$FLOW" --rev "$REV" --limits '{"tokens":2200000}'
"$D" resume
```

The extension history stays in `budget_extensions`. It preserves the step,
review evidence and revision. Continue only when `paused` is false. All
reviews, Gate B and publication checks still apply.

## Action protocol

Read the [current step instructions](context.md#current-step-instructions)
from the latest view or `"$D" --compact next`. Use `status` for full state,
including file names and commands. Both queries are read-only.

| Stage | Procedure | Engine reference |
|---|---|---|
| Start | [Intake](../skills/deliver/references/intake.md) and [setup](../skills/deliver/references/setup.md) | [Routes](engine-routes.md) |
| Design | [Prototype, contract and specification](../skills/deliver/references/design.md) | [Handoffs](context.md) |
| Changes | [Implementation and checks](../skills/deliver/references/work.md) and [review](../skills/deliver/references/review.md) | [Regression evidence](operations.md#regression-evidence) |
| Approval | [Operator decisions and terminal commands](../skills/deliver/references/gates.md) | [Chat decisions](hosts.md#chat-decisions) and [Gate B evidence](operations.md#gate-b-evidence) |
| Delivery | [Publication](../skills/deliver/references/publication.md) and [CI](../skills/deliver/references/ci.md) | [Checkpoints](publication.md) and [CI policy](ci.md) |
| Interruption | [Recovery](../skills/deliver/references/recovery.md) | [Diagnostics](diagnostics.md) |

Events bind to the flow and revision before dispatch. Stale revisions fail.
An identical retry returns the current state with `duplicate=true`. A
recorded test failure can be a successful transition. Check the returned
step even on exit zero. The engine validates the gate, snapshot and
operator decision. Automatic publication needs a matching chat approval
bound to a plan. Terminal approvals and flows without such a plan keep
manual publication. Only an authorized operator may invoke interactive
publication without `--mr-id`. CI batches default to 120 observations at
15 second intervals. The range for `--polls` is 1 through 240. A second
confirmed code failure blocks the workflow.

`resume` refreshes the session and derived progress. At ci in native
GitHub enforce flows it also records one fresh observation for the
published SHA. Success closes the flow and updates metrics. During a
follow-up it reconciles the previous PR. Only an unchanged published
tree without corrective work can return to ci or done. Otherwise inspect
previous_ci. Resuming a checkpointed chat publication can complete
authorized writes after verifying the host receipt and remote evidence.
Ambiguous writes require manual inspection. See [CI policy](ci.md) and
[diagnostics](diagnostics.md). A repeated
resume of a finished task only refreshes projections. Submit `abort` on
explicit cancellation. A pending external write needs reconciliation first.
Terminal records are retained for diagnosis and marked done in progress.
Back up wanted local artifacts before approved worktree removal.
[Local metrics](reliability.md) remain in the common Git directory.

## Recovery, comparison and limits

- Each update takes a worktree lock, checks the revision and atomically replaces
  state.json with its embedded journal. A failed projection can be rebuilt with
  resume. Preserve damaged state for diagnosis. Checksums detect accidental
  changes. They cannot establish who wrote a file.
- To migrate v1 explicitly, invoke `migrate --config .agents/deliver/config.json`
  with any missing intake flags. The original is retained as state.v1.json.
  Supply `--from-step gate_b` only after resolving an ambiguous label. Unbound
  approvals are never imported. Code-first light at Gate B repeats green and
  review. Existing confirmed MR/PR watches with a full SHA resume at ci.
  Legacy publication of uncertain outcome requires manual reconciliation.
  If red evidence cannot be reconstructed, finish on legacy or start clean.
- To compare locally, prefix every command with `--shadow`, starting with
  init on a clean linked checkout. Feed events such as
  `--shadow event green --observed '{"passed":true,"next_step":"review"}'`
  plus the usual --flow, --rev and --id. Optional next_step is the legacy result.
  Divergences are recorded in shadow.json. Invalid transitions return an error.
  No build, agent, publication, approval prompt or CI call is executed. Shadow
  state cannot be promoted. Its measurements are grouped separately.
- The guard compares Git-visible files, symlinks, index and HEAD of the
  worktree and main checkout. It cannot observe ignored files, writes outside
  those trees or edits reverted between observations. Submodules and unusual
  Git layouts may require manual handling. The default is `strict`. To confirm
  your own changes in main, opt into [interactive review](operations.md#reviewing-changes-in-the-main-checkout)
  before intake.
  File scans cost time proportional to checkout size. This is not a sandbox.
  Separate credentials and host permissions are necessary to prevent direct
  writes by other processes. See [verified host capabilities](hosts.md).
