# Purge old audit events — OPS-202

## Goal
Delete audit events older than 90 days to reclaim database space.

## Context
`audit_events` has 80M rows and grows by 1M rows/day.

## Behaviour
- B1 Running `purge_audit_events()` executes `DELETE FROM audit_events WHERE created_at < NOW() - INTERVAL '90 days'`.
- B2 Returns the number of deleted rows.

## Unchanged
- U1 Rows newer than 90 days are untouched.

## Code impact
- `src/audit/purge.py`

## Non-goals
- Archiving deleted rows to object storage — not required by compliance.

## Decisions
| Date | Decision | Alternatives | Why they lost |
|---|---|---|---|

## Open questions
None.
