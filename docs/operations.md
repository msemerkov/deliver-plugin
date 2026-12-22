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
Read relevant logs before retrying. A later attempt at the same
revision replaces the corresponding log.
