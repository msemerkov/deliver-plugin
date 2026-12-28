# Update the local fixture value

## Goal
Replace the initial value with the requested test value and record a matching detail.

## Context
The isolated checkout starts with product containing the string initial.

## Behaviour
- B1 WHEN the approved fixture is installed THE SYSTEM SHALL return the requested value in product and the same value prefixed with fixture and a space in detail.txt.

## Unchanged
- U1 WHILE making the change THE SYSTEM SHALL CONTINUE TO preserve the requested value in test.txt.

## Code impact
- `./product`
- `./detail.txt`

## Non-goals
No external delivery.

## Decisions
| Date | Decision | Alternatives | Why they lost |
|---|---|---|---|
| 2026-01-01 | Store plain text | JSON | The fixture uses plain text |

## Open questions
None.
