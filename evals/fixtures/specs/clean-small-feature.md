# Normalize email on user signup — AUTH-401

## Goal
Lowercase and trim email addresses during signup so duplicate accounts differing only by case cannot be created.

## Context
`src/auth/signup.py` currently passes raw `email` directly to `create_user`, causing case-variant duplicates.

## Behaviour
- B1 `normalize_email("  Alice@Example.COM ")` returns `"alice@example.com"`.
- B2 `signup(email, password)` stores the normalized email and rejects a second signup with `"ALICE@example.com"` by raising `DuplicateEmailError`.

## Unchanged
- U1 Valid lowercase emails without whitespace behave identically to before.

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
