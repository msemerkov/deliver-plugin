# Add configurable retry limit for webhook delivery — HOOK-502

## Goal
Allow operators to cap webhook delivery retries via `WEBHOOK_MAX_RETRIES` instead of a hardcoded retry count.

## Context
`src/webhooks/sender.py` retries failed HTTP calls up to a hardcoded constant `5`.

## Behaviour
- B1 WHEN `WEBHOOK_MAX_RETRIES` is set to a positive integer `N` THE SYSTEM SHALL attempt at most `N` retries in `send_webhook` after the initial request.
- B2 WHEN `WEBHOOK_MAX_RETRIES` is unset THE SYSTEM SHALL default `send_webhook` to `5` retries.
- B3 IF `WEBHOOK_MAX_RETRIES` is non-integer or `< 0` THEN THE SYSTEM SHALL raise `ValueError` in `load_config()`.

## Unchanged
- U1 WHILE retries are attempted THE SYSTEM SHALL CONTINUE TO apply the existing exponential backoff timing between retries.

## Code impact
- `src/webhooks/sender.py`

## Non-goals
- Per-endpoint retry overrides — single global limit is sufficient for current traffic.

## Decisions
| Date | Decision | Alternatives | Why they lost |
|---|---|---|---|
| 2026-12-08 | Read from env var `WEBHOOK_MAX_RETRIES` with default 5 | Hardcoded constant | Ops need to tune retries during partner outages without redeploying |

## Open questions
None.
