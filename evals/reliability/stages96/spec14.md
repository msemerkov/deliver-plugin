# Duplicate publication events

## Goal
Prevent duplicate journal entries from inflating recorded interventions.

## Context
metrics.project counts interventions over the raw journal while elapsed time already uses first occurrences.

## Behaviour
- B1 WHEN an event_id recurs in a flow THE SYSTEM SHALL use only its first journal occurrence for recorded_interventions even if later payloads conflict.
- B2 IF event IDs differ THEN THE SYSTEM SHALL count each qualifying ID independently, once for an operator publication or evidence.intervention equal to true, including when both signals are present.

## Unchanged
- U1 WHEN projecting a flow THE SYSTEM SHALL CONTINUE TO preserve the journal, active time and publication duration using first occurrences, gate wait exclusion and existing handling of malformed evidence and completed_at.

## Code impact
- lib/deliver_engine/metrics.py in project
- tests/engine/test_metrics.py in Measurements covering exact and conflicting repeats, distinct IDs, both intervention signals, publication duration and journal preservation

## Non-goals
No change to journal format, storage, CI, publication or manual labels.

## Decisions
| Date | Decision | Alternatives | Why they lost |
|---|---|---|---|
| 2026-12-24 | First occurrence per ID | Last occurrence | Later repeats could change previously recorded interventions. |

## Open questions
None.
