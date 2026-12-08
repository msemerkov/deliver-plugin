# Add configurable retry limit for webhook delivery — HOOK-502

## Goal
Allow operators to cap webhook delivery retries via `WEBHOOK_MAX_RETRIES` instead of a hardcoded retry count.

## Context
`src/webhooks/sender.py` retries failed HTTP calls up to a hardcoded constant `5`.

## Behaviour
- B1 When `WEBHOOK_MAX_RETRIES` is set to a positive integer `N`, `send_webhook` attempts at most `N` retries after the initial request.
- B2 When `WEBHOOK_MAX_RETRIES` is unset, `send_webhook` defaults to `5` retries.
- B3 When `WEBHOOK_MAX_RETRIES` is non-integer or `< 0`, `load_config()` raises `ValueError`.

## Unchanged
- U1 Exponential backoff timing between retries is unchanged.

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
