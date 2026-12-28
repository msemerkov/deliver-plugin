# Claude admission for isolated review jobs

For isolated Claude admission jobs use the following procedure. A job never replaces an engine gate.
Use a trusted macOS or Linux installation. Linux requires a dedicated, unprivileged,
loopback-only environment with Landlock ABI 6 or newer and seccomp. Stop if unavailable.
Use an absolute Claude CLI, dedicated loopback Messages relay port
and trusted absolute consumer outside the export. Never take these from repository settings.
Prepare a fresh private JOB path and a separate read-only EXPORT of the exact review inputs
with brief.md, scope, profile, spec, diff and relevant files. Include prior snapshots for retries.
Use this command for each required review cycle (1 through 3).

```
"$D" admit-claude JOB EXPORT CYCLE STAGE /absolute/claude PORT -- /absolute/consumer [args...]
```

Choose `spec` for specification review, `combined` for light/minor, `major` for major
(both reviewers in separate sequential sessions). The consumer reads the verified bundle
from stdin (base64 files, snapshot_sha256, reports keyed by role). Use only those bytes.
Continue to the human gate only on exit 0 and accepted=true for this exact snapshot.
On objections inspect the assigned report for fixes and repeat with a fresh job.
On missing prerequisites, changed inputs or any other failure stop. No direct Agent,
standalone validator, parent success or hook result can substitute for admission.
