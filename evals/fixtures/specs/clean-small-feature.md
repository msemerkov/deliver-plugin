# Normalize email on user signup — AUTH-401

## Goal
Lowercase and trim email addresses during signup so duplicate accounts differing only by case cannot be created.

## Context
`src/auth/signup.py` currently passes raw `email` directly to `create_user`, causing case-variant duplicates.

## Behaviour
- B1 WHEN `normalize_email("  Alice@Example.COM ")` is called THE SYSTEM SHALL return `"alice@example.com"`.
- B2 WHEN `signup(email, password)` is called THE SYSTEM SHALL store the normalized email, and IF a user with `"ALICE@example.com"` already exists THEN THE SYSTEM SHALL raise `DuplicateEmailError`.

## Unchanged
- U1 WHILE valid lowercase emails without surrounding whitespace are passed THE SYSTEM SHALL CONTINUE TO store and look up the identical email string.

## Code impact
- `src/auth/signup.py`

## Non-goals
- Backfilling existing database rows — handled in a separate migration ticket AUTH-402.

## Decisions
| Date | Decision | Alternatives | Why they lost |
|---|---|---|---|
| 2026-12-08 | Normalize only ASCII trim + lowercase | Full Unicode NFKC | RFC 5321 local-part folding risks colliding distinct addresses |

## Open questions
None.
