# Grouped operations and compact output

Run from the root of the linked worktree. Set `D` to the trusted
`bin/deliver-engine` as in the [operator guide](engine.md). Read the current
flow ID and revision from the previous result. Use a unique event ID for
each new batch.

```sh
"$D" --compact next
"$D" git-check
"$D" --compact run --flow "$FLOW" --rev "$REV" --id "checks-$REV"
```

## Choosing a command

- Use `git-check` before and after a delegated edit when the next operation
  does not already check Git. It verifies worktree identity, compares the
  main checkout with its current baseline including pre-existing edits,
  and checks the current writer's scope. It reports changed paths since
  the last event without modifying Git or advancing the workflow. Use
  `preflight` for a strict read-only check after recording edits.
- At RED, `run` checks the tester's scope and records the configured
  expected failure. At GREEN it validates the snapshot and runs configured
  checks in order until the first required failure.
  Both paths use the normal event handler. The result gives the next step
  and includes exact review report paths and fields when review is due.
- At CI, `run` waits for observations. At any other step it inspects the
  state and stops, including at a gate or publication. Record writer and
  review events explicitly. Only use [ship](publication.md) to start
  automatic publication after the required approval.

## Named local checks

Use `local_checks` in the intake profile for additional GREEN commands.
The following fragment adds a mandatory lint check and an optional type check.

```json
{
  "test": ["python3", "-m", "unittest", "discover"],
  "local_checks": [
    {"id": "lint", "argv": ["ruff", "check", "src"], "required": true},
    {"id": "typecheck", "argv": ["mypy", "src"], "required": false}
  ]
}
```

- `init` (including compact output) shows the resolved `local_checks` plan.
  Check the commands before running them. The legacy fields `build`, `test`
  and `coverage` run once each in that order when present. They are required.
  Entries from the list follow in declaration order. To choose another
  order, put all commands in the list. Exactly one required `test` must
  exist across both forms. Only that command runs at RED and on base rechecks.
- Each entry needs a unique ID, a nonempty argument array and a boolean
  `required`. Start an ID with a lowercase ASCII letter and use up to 64
  lowercase letters, digits, underscores or hyphens. `recheck` and `rejected`
  are reserved. Unknown profile keys, extra entry fields and duplicate JSON
  keys fail intake. Move top-level `lint` and `typecheck` into the list.
- Exit 0 means success. Use exit 77 in a wrapper to report a skipped check.
  A required skip, missing result, timeout or failure blocks GREEN.
  Wrappers must propagate unsuccessful results. The engine cannot detect
  a skip hidden behind exit 0 for an arbitrary command.
- An optional failure, skip, timeout or missing executable is recorded in
  `last_checks` with its reason and log. `optional_failures` lists those IDs
  separately from blocking failures. Subsequent checks still run. All
  commands remain subject to workspace and regression evidence checks.
  The engine compares the checkout, spec and contract after each command.
  A change stops the attempt before the next command can run. Inspect the
  edits before retrying. Keep transient output outside the snapshot.
- `analyze` compares configured commands to CI text. It never schedules a
  discovered command. Review it with the operator before adding it at intake.
  Remote job requirements remain in `required_checks`.

## Waiting and recovery

Give the foreground command enough time to finish. Each local check has a
separate configuration timeout (default 900 seconds). A CI batch uses
`--polls 120` by default, accepts 1 through 240 and sleeps 15 seconds
between observations. Allow extra time for the forge requests. The engine
releases its lock between observations and persists each result. Wait on
the same process instead of issuing separate status commands per poll.

After an interrupted wait read `--compact next` and continue only if the
step is still CI, using the new revision. The CI loop uses revision-bound
observation IDs. Replaying a recorded RED or GREEN with its original
flow, revision and ID returns the current view with `duplicate` and skips
execution. An unrelated stale request fails. An interruption before the
event is recorded may require running checks again.

## Regression evidence

In tests-first flows, select a specific test at intake. The engine passes an
absolute, per-attempt file name in `DELIVER_TEST_REPORT` to the test command.
Use a trusted runner or wrapper that writes its fresh report there and preserves
the runner's exit status. For example, with pytest-json-report installed,
include these fields in the [configuration](engine.md#start-and-roll-back):

```json
{
  "tests": ["tests/test_slug.py"],
  "test": ["sh", "-c", "exec python3 -m pytest --json-report --json-report-file=\"$DELIVER_TEST_REPORT\" tests"],
  "regression": {"format": "pytest", "path": "tests/test_slug.py", "id": "tests/test_slug.py::test_slug"},
  "expected_failure": "hello---world"
}
```

| Format | Exact target ID | Evidence |
|---|---|---|
| `pytest` | `nodeid` including parameters | Call outcome and assertion message, successful setup and teardown |
| `junit` | `classname.name`, or `name` without a class | A testcase failure identifying an assertion, no error or skip |
| `jest` | `fullName` | Failed assertion with matcher details or an assertion diagnostic |

Use a unique ID and a repository-relative test file in the declared test
scope. RED requires exit 1, exactly one failing target and the marker in its
assertion evidence. GREEN requires exit 0 and a recorded pass of that same
test. Missing, skipped, duplicate or unrecognised results do not qualify.
A suite with other failing tests cannot establish the target failure.
For JUnit, declared tests, failures, errors and skipped counts must agree
with the test cases in each suite. An explicit failure type must identify
an assertion. Without a type, the message (or body if no message was
provided) must start with an assertion diagnostic. Deliver 3.1.1 also
accepts a pytest message starting with `assert ` followed by an expression
when the type is absent. A bare assert in a traceback or stdout alone
cannot establish RED.

For `expected_failure_missing`, read `diagnostic.detail` in the refusal or
`next`, or inspect the check's `detail` under `evidence.attempts`. For example,
`import_error` and `test_error` indicate runner errors, `target_missing` and
`wrong_failure_target` identify selection problems, and `multiple_failures`,
`not_assertion` and `marker_missing` distinguish failed proof conditions.
The exit code is reported separately.

After this refusal at RED, retry `handoff --role tester` directly. The engine
checks the latest attempt for this flow and revision, the target file and
the digest of all test paths. HEAD, index, non-test files, specification and
contracts must still match the recorded state. If `red_test_hash_mismatch`
appears, inspect the diff before continuing. Preserve the edits. A handoff
does not accept RED or advance the revision. Run RED again after corrections.
Standalone `preflight` still requires a clean snapshot.
With `regression.targeted: true` (tests-first JUnit), report the full list of
IDs in `<discovery><test id="..."/></discovery>` on every run. RED runs only
the target. GREEN runs every discovered test, including all IDs retained
from earlier accepted runs across invalidations. Declare any existing skips
in `regression.baseline_skips` before starting. The default is an empty list.
The target must always run.

Code-first flows retain the normal command exit checks.

Without a suite report use `python3 [-B] relative/test.py` with a single
top-level `assert` as its final statement. The engine runs the script with
`runpy`, checks that the failure comes from that line, and records normal
completion separately from early exits. Keep assertions enabled. A printed
marker, import error or build failure cannot establish RED.

The engine binds RED to the target, file SHA-256 and a digest of all snapshotted
test paths. After an accepted RED, any return to RED via invalidation
and any change to the test scope before GREEN require a fresh failure in
a temporary local clone. The engine retrieves the original HEAD from the
first accepted RED in the journal and overlays the current tests there. Use relative project paths and make dependencies available outside
the checkout. Ignored build products are absent. The clone isolates working
files, but commands still run with the operator's permissions. If a changed
test passes on the base, inspect the recheck log and restore a meaningful
regression test before retrying. For older states without test hashes use
`invalidate` to return from review or a gate to GREEN and recheck against
the recorded diff base. Restart with an explicit target if the old runner
cannot supply evidence. Never edit the stored state to add proof.

## Requirement matrix

Before GREEN the orchestrator records the tester's mapping. On light, the
orchestrator does this directly from the confirmed plan. Run `"$D" matrix
--template` in the worktree and save the JSON as
`.agents/deliver/matrix.json`. Both matrix commands are read-only.
Keep the generated `flow_id`, `spec_hash` and `contract_hash`. Edit the
`format` and `requirements` fields, for example:

```json
{
  "format": "pytest",
  "requirements": [
    {"id": "B1", "tests": ["tests/test_slug.py::test_spaces"]},
    {"id": "U1", "tests": [], "gap": "Manual keyboard check pending"},
    {"id": "AUTH-401", "tests": ["tests/test_slug.py::test_spaces", "tests/test_slug.py::test_case"]}
  ]
}
```

- The template extracts numbered B/U entries from the specification. For
  light it numbers top-level list items P1, P2, … in order. A prose-only
  plan starts at P1. Add project-specific IDs explicitly. Review the
  inventory against the source, particularly for custom formats. Omitted
  detected IDs remain uncovered. Use unique IDs and one row per requirement.
  B/U IDs must be unique across the full set of specification files.
  Both template generation and GREEN with a mapping reject repeated IDs
  with `duplicate_requirement`. Resolve collisions in the specs and renew
  the affected approvals before regenerating the mapping.
- Enter exact test IDs from the [runner report](#regression-evidence).
  Never enter outcomes. Use short gap descriptions without sensitive text.
  The mapping describes intended coverage. Reviewers still check whether the
  assertions prove the requirement.
- GREEN reads only the current `test` attempt. In code-first mode choose
  `pytest`, `junit` or `jest` and have the runner write to
  `DELIVER_TEST_REPORT`. With `none`, mapped tests remain unverified.
  For tests-first keep the generated format. In `script` mode use the
  relative script path as the test ID. Keep reported paths inside the test
  scope. Each Jest suite must supply its source path in `name`. Missing or
  blank names invalidate the report for RED, GREEN regression verification
  and coverage. When JUnit omits file paths, IDs must be unique across the suite.
- A requirement is covered only when it has tests, each passed exactly
  once and no gap was declared. Missing, skipped, failed, ambiguous or
  unverified tests leave a gap. A passing command alone cannot confer
  coverage. An absent mapping leaves older flows usable without a matrix.
- After GREEN use `"$D" matrix` for the individual outcomes, reasons, source
  hashes, snapshot and GREEN revision. `next` and `resume` include covered
  and uncovered IDs. The engine reads the accepted journal entry, so
  editing the input later cannot change the recorded result. To update the
  mapping during review, invalidate and rerun GREEN. Regenerate the template
  after requirements change and review all links before reusing them.
- Use only a `current` matrix. A `stale` or `missing` result supplies no
  coverage evidence. Report gaps at Gate B. The matrix does not grant
  approval or replace required checks.

## Reviewing changes in the main checkout

The default `"main_checkout": "strict"` stops on any observed difference
from the snapshot taken at intake. To allow explicit operator decisions,
set `"main_checkout": "interactive"` in the flow configuration before
`init`. This applies only to enforced flows. A change pauses work even
when the main checkout already contained uncommitted edits at intake.
Neither mode blocks filesystem writes. See the [host tests](hosts.md#worktree-write-isolation)
for why `isolated` is unavailable.

Run these commands from the linked worktree. Take FLOW and REV from
`next`. The operator must run the second command in a terminal.

```sh
"$D" next
"$D" review-main --flow "$FLOW" --rev "$REV"
```

Check the added, modified and deleted paths against your own edits.
The preview compares against the last accepted snapshot. It also shows
changes to HEAD, branch and index digest. Check staged changes separately
with `git diff --cached` in the main checkout. The engine stores fingerprints
and cannot reconstruct earlier uncommitted text or identify the author.
Never approve an unexplained difference.

Enter `approve CODE` or `reject CODE` with the displayed code. Both decisions
append an operator event named `main_baseline` and increment the revision
without advancing the step. Only approval replaces the main baseline.
Rejection keeps the pause. Missing or incorrect input, concurrent decisions
and changes observed on the second scan leave the proposed baseline
unaccepted. No files are restored or staged. The agent's worktree retains
its own snapshot and scope checks.

The task budget must allow the decision both before and after the prompt.
After switching metered sessions, run `resume` and supply usage for both
sessions. This leaves main changes pending. If the agent also edited files
after review, use `invalidate` to recheck those edits. When publication stops
after staging, the index must still match the approved files at the same HEAD.

Read `next` again before resuming. Use the new revision for pending reports
and decisions. Completed checks and reviews stay bound to the agent's
snapshot. A baseline decision never authorizes publication. After Gate B
it also prevents reuse of an earlier automatic publication authorization.
Resolve pending external writes before changing the baseline.

## Gate B evidence

Run `"$D" evidence` in the linked worktree before asking for Gate B approval
and again after a restart. In enforce mode both `next` and `resume` include
the command in `evidence`, including in compact output. The command reads
local state without advancing the flow, executing checks or contacting a
forge. It also works when a task budget is paused.

- Compare `diff_base`, `snapshot`, `spec_hash`, `contract_hash` and
  `changed_files` with the proposed change. The file list includes untracked
  files and deletions relative to the base. It excludes workflow data.
- `attempts` lists retained local attempts by input revision and attempt
  number. `accepted` means the journal recorded that attempt, including a
  failed check. A rejected or interrupted attempt cannot prove success.
  Inspect `red`, `checks`, `optional_failures` and `matrix` for the results.
  Explain coverage gaps and optional failures to the operator.
- `review` holds the latest completed code review, including MINOR findings.
  Check `review_revision` and `reviewed_snapshot` when reading history outside
  Gate B. `reviews` includes earlier rounds and specification reviews.
  Reviewers may record departures from the plan in a top-level `deviations`
  array of strings. The engine keeps these notes from both reviewers when
  merging reports. The accepted journal entry survives removal or replacement
  of the original report files.
- Inspect `publication_plan`, `required_checks`, `warnings` and
  `missing_local_count`. Review the exact commands locally in `next`.
  The summary excludes command lines, log bodies, raw runner output, remote
  URLs and extra report fields. It masks common credential patterns, including
  sensitive flags with space-separated or equals-separated values. Keep
  secrets out of free text, test IDs, labels, messages and paths.

At Gate B, `blockers` must be empty. Outside Gate B it contains
`not_at_gate_b`. The engine checks the workspace, review binding, accepted
GREEN, required logs and associated runner reports, RED for tests-first
and the publication plan. It checks again when accepting a decision from
chat or a terminal. A clean summary still needs explicit operator approval.

If `next` reports `incomplete_gate_evidence`, inspect `evidence_blockers`.
The orchestrator handoff, `next` and `resume` exclude approval while these
blockers remain.
Resolve unexpected changes first. For missing artifacts or older reviews
without recorded findings, use `invalidate`, rerun GREEN and repeat review.
A missing RED artifact triggers a fresh regression check against the
original base. A changed light plan requires a new intake.

## Diagnostics

For a rejected check, missing CI job, stale snapshot or budget pause, read
`diagnostic` in the normal or compact response. A refused command still
returns exit 1 and JSON on stderr. A pending observation or paused flow
can return exit 0. The existing `reason`, `expected` and revision retain
their meanings. `diagnostic.reason` identifies the specific problem,
`hint` describes the recovery and `evidence` names a read-only command.

| Situation | How to use `diagnostic.next_action` |
|---|---|
| RED did not prove the assertion | Find `revision` and `attempt` under `deliver-engine evidence`. Exit 0 can mean the runner missed the test. Exit 1 can also mean setup or import failed. Inspect the report and marker, then retry `red`. A base recheck during GREEN retries `green`. |
| Required CI jobs have no verified success | Check `missing_checks` against the published SHA and job configuration. Wait for the jobs and poll with the `ci` event. Do not republish. |
| Main checkout needs confirmation | Stop delegated edits. Ask the operator to [review the current snapshot](#reviewing-changes-in-the-main-checkout) with `review-main`. Repeat the preview if it changed. |
| Snapshot or evidence changed | Inspect `deliver-engine evidence` and preserve local edits. When the diagnostic recommends `invalidate` at Gate B, repeat checks and review before seeking approval. Resolve changes outside the allowed scope separately. A changed light plan requires new intake. |
| Usage unavailable | `refresh_usage` means updating the [usage sample](engine.md#task-budget) outside the engine. For `resume_required`, run `resume` first. Read `next` again. |
| A limit was reached | Inspect `task_budget` in `next`. Ask the operator to use `extend-budget` or abort. Refresh missing measurements first if both conditions apply. |

Only submit events listed in `expected`. Some recovery actions are separate
commands or operator tasks. A hint grants no permission and changes no state.
`next` and `resume` show the most recent refused check only for the current
revision and step. Budget pauses take precedence. Share the diagnostic
instead of raw logs or full `status`, which includes the task configuration.

Place `--compact` before the command. Use compact `next` at gates to
retain the exact choices and approval evidence. Compact `status` omits
the full journal, configuration and checkout inventories. Omit the
flag for full output. The state and evidence on disk remain unchanged by
the output format.

Inspect `last_checks` for exit codes and paths to the combined stdout
and stderr logs. An accepted RED is marked `expected_failure`. A failed
GREEN names `failed_checks` and returns the next repair step. A missing
RED marker or timed-out check returns the log path with the error.
Timeout logs contain only the output captured before interruption.
Read relevant logs before retrying. Logs use
`.agents/deliver/checks/<flow>/<revision>/<attempt>/<command>.log`.
The adjacent JSON records the path, SHA-256, exit code (null on timeout or
launch error) and reason. A runner report uses the `.report` suffix.
`recheck` identifies the isolated base run. A refused attempt also has
`rejected.json`, even when no journal entry was accepted. Keep these files
local because output and reports may contain sensitive data.

Run `"$D" prune-logs` from the linked worktree to remove check artifacts
for the current flow 30 days after completion or abort. Earlier runs and
active flows retain their evidence. This is explicit cleanup. It leaves the
journal and unrelated files intact and does not run on read-only commands.
