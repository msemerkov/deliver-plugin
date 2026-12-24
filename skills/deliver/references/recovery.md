## Recovery

For GitHub discrepancies or merges run `reconcile --dry-run` in the matching
worktree (even done). Use `reconcile` for requested sync, --all only for
repo-wide requests. Report errors, ci_status, pr_status and delivery_status
separately. Only completed means delivered. Never merge via reconciliation.

A pending external write needs reconciliation before abort. Resume may finish authorized writes after receipt and remote verification. Inspect ambiguous writes manually (docs/publication.md). For CI interruptions and reruns see references/ci.md. Check previous_ci during follow-up.

## Task budget

Stop on pause. Show usage and limits. Ask the operator to restore measurements, extend or abort per docs/engine.md#task-budget. Never supply estimated readings.

## Stop

When blocked, report cause, cycles and evidence. `done` or `aborted`: stop.
On explicit cancellation submit abort, retain files and report branch and path.
Removal of the worktree or branch needs separate approval.
