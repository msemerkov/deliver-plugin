# Late CI observations

## Goal
Measure active delivery time without counting delays before observing a verified CI completion.

## Context
project currently shortens elapsed time only for ci and can accept missing commit information.

## Behaviour
- B1 WHEN a done flow ends with successful ci or sync_ci for the same nonblank pushed SHA and completed_at lies between publication into ci and observation inclusive THE SYSTEM SHALL use completion as the cutoff for active seconds, stage seconds and updated.
- B2 IF any prerequisite is missing, including an empty, whitespace-only or absent SHA on either side, or completion outside the interval THEN THE SYSTEM SHALL retain observation time.

## Unchanged
- U1 WHEN computing metrics THE SYSTEM SHALL CONTINUE TO preserve journal timestamps and exclude gate wait time from active seconds.

## Code impact
- lib/deliver_engine/metrics.py in project
- tests/engine/test_metrics.py in Measurements

## Non-goals
No change to the CI decision, publication, timestamp parsing or journal format.

## Decisions
| Date | Decision | Alternatives | Why they lost |
|---|---|---|---|
| 2026-12-24 | Require exact nonblank SHA equality | Treat absent values as equivalent | Missing evidence cannot identify a commit. |

## Open questions
None.
