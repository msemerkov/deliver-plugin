## CI

Use `"$D" ship --flow <flow_id> --rev <revision>` for authorized chat publication to resume polling.
For manual publication submit event ci once per observation with current coordinates.
Wait on the same foreground process in long intervals. Avoid parallel forge polling.
Continue pending/running batches automatically while checks are active.
GitHub labeling may replace canceled runs. Use resume to reconcile CI
after an interruption or a later rerun. Report success only when the
engine records done for the published SHA. Never substitute a separate
forge CLI result for this transition.
If no checks appear after a full batch, inspect the forge and report the
missing checks. Stop on manual, skipped, canceled or uncertain outcomes.
Report PR/MR link, SHA and final CI result. Never repeat
a push on resume. On GitHub success Claude Code may suggest /steward once.

## Diagnosis

On failure inspect failure_kind and failure_evidence.
Keep infrastructure, flaky and unknown errors at ci for diagnosis. Resume
after a remote rerun. Use event fix_ci only after confirming a code defect
requiring a correction. Stop for non-mechanical changes. Mechanical fixes must pass the full workflow and a
fresh Gate B.
