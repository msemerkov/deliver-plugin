# Recurring failure counts

## Goal
Distinguish a repeated cause across flows from multiple events in one flow.

## Context
The metrics summary currently reports a cause as recurring after one affected flow.

## Behaviour
- B1 WHEN a cause affects at least two distinct flows in a report group THE SYSTEM SHALL include it in recurring_failures with the distinct flow count and all its events, including repeats.
- B2 IF fewer than two distinct flows in that group have the cause THEN THE SYSTEM SHALL omit it from recurring_failures regardless of event count.

## Unchanged
- U1 WHEN summarizing flows THE SYSTEM SHALL CONTINUE TO count every distinct event in failure_counts including singleton causes, preserving event deduplication, grouping and latest-snapshot semantics.

## Code impact
- lib/deliver_engine/metrics.py in summarize
- tests/engine/test_metrics.py in Measurements

## Non-goals
No change to event projection, storage, CI or publication.

## Decisions
| Date | Decision | Alternatives | Why they lost |
|---|---|---|---|
| 2026-12-24 | Count affected flows per cause | Count events for recurrence | One flow can generate multiple events. |

## Open questions
None.
