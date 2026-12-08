# <task> — <ticket>

## Goal
One or two sentences: what changes for whom.

## Context
Ticket, links, current behaviour.

## Behaviour
Numbered observable EARS contracts (`WHEN … THE SYSTEM SHALL …`), each testable on its own:
- B1 WHEN <trigger/event> [WHILE <state>] THE SYSTEM SHALL <observable outcome>.
- B2 IF <unwanted condition> THEN THE SYSTEM SHALL <observable outcome>.

## Unchanged
Preserved behaviour in EARS form:
- U1 WHILE <existing condition> THE SYSTEM SHALL CONTINUE TO <preserved behaviour>.

## Code impact
Concrete files, or a directory plus the files in it. The implementer's
`scope_paths` are derived from this section.

## Non-goals
Each with a reason.

## Decisions
| Date | Decision | Alternatives | Why they lost |
|---|---|---|---|

## Open questions
Every open point is either a dated row in Decisions or listed here.
