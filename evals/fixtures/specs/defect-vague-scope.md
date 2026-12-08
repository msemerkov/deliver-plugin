# Add invoice export — BILL-101

## Goal
Export monthly invoices as CSV for finance users.

## Context
Finance currently copies totals manually from the dashboard.

## Behaviour
- B1 Calling `export_invoices(month)` returns CSV rows with columns `id,amount,currency`.
- B2 Empty months return only the header row.

## Unchanged
- U1 Existing PDF export output is unchanged.

## Code impact
Somewhere in the billing area and related helpers.

## Non-goals
- Streaming export — monthly volume is under 500 rows.

## Decisions
| Date | Decision | Alternatives | Why they lost |
|---|---|---|---|
| 2026-12-08 | Use stdlib `csv` | `pandas` | Unnecessary heavy dependency |

## Open questions
None.
