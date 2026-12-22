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
  main checkout with the initial snapshot including pre-existing edits,
  and checks the current writer's scope. It reports changed paths since
  the last event without modifying Git or advancing the workflow. Use
  `preflight` for a strict read-only check after recording edits.
- At RED, `run` checks the tester's scope and records the configured
  expected failure. At GREEN it validates the snapshot and runs configured
  build, test and coverage checks in order until the first failure.
  Both paths use the normal event handler. The result gives the next step
  and includes exact review report paths and fields when review is due.
- At CI, `run` waits for observations. At any other step it inspects the
  state and stops, including at a gate or publication. Record writer and
  review events explicitly. Only use [ship](publication.md) to start
  automatic publication after the required approval.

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
provided) must start with an assertion diagnostic. A nested traceback
alone cannot establish RED.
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

## Diagnostics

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
