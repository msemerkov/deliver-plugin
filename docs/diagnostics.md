# Local diagnostics

Run `bin/deliver-engine doctor` from the checkout being diagnosed. Check
`ok`, then the individual booleans. The command checks the engine and skill,
Python, Git, Bash, jq, origin URLs and chat integration. For Codex it verifies
the installed skill copy, engine link and prompt hook registration. In a
Claude plugin environment it checks the hook manifest and session. A
registered hook still needs to be trusted and dispatched by the client.

On github.com and gitlab.com it runs the corresponding CLI's
`auth status` with a 12 second timeout and discards stdout and stderr. This
may contact the forge. A successful account check does not establish write
access to the current project. For a self-hosted forge verify credentials
separately. The diagnostic never prints the remote URL or credentials.

Run `bin/deliver-engine status --all` from any checkout of a repository to
list its nonterminal v2 tasks, including blocked tasks. It checks each state
file independently and returns a separate `errors` list. Legacy entries have
limited fields and need manual verification. The command does not poll CI,
change sessions or repair any files.

## Codex skill freshness

The Codex installer copies SKILL.md and links the engine. After updating
the plugin checkout, run the installed launcher with the same Codex home.

```sh
"${CODEX_HOME:-$HOME/.codex}/skills/deliver/bin/deliver-engine" doctor
```

Read `codex_skill` independently of forge authentication and hook status.
Only `match` sets `checks.codex_install` to true. Full and compact output
use the same fields. The Claude plugin branch uses its own checks.

| Status | Reason | Action |
|---|---|---|
| `match` | `identical` | The regular copy matches the engine checkout byte for byte. |
| `mismatch` | `content_changed` | Review both files. Either the checkout or the installed copy may have changed. |
| `unavailable` | `source_unavailable` | Restore the engine checkout's skills/deliver/SKILL.md and its read permissions. |
| `unavailable` | `installed_missing`, `installed_symlink`, `installed_unavailable` | Check CODEX_HOME, permissions and the installed file type. Codex requires a regular copy. |
| `unavailable` | `engine_mismatch`, `engine_unavailable` | Verify the launcher link and checkout before comparing. If the launcher is missing, run doctor from the trusted plugin checkout. |

The diagnostic prints a `hint` on failure and never edits or prints either
file. Save any local edits separately before updating. An explicit reinstall
replaces the installed copy. From the trusted plugin checkout, with the
same CODEX_HOME, run `bash scripts/install.sh --target codex`. Repeat
`doctor` and start a fresh session to load the updated instructions.

## Review before publication

The optional base-commit file `.github/deliver.json` declares project policy.

```json
{
  "label_rules": {
    "documentation": ["docs/**", "README.md"],
    "mobile": ["mobile/**"]
  },
  "required_checks": ["lint", "test"]
}
```

The analyzer applies repository-relative Git glob pathspecs to modified,
deleted and untracked paths. Renames include the source and destination.
When a base workflow references both `gate-files-check.sh` and `gate-change`,
it also reads the base `.claude/settings.json` entries of the form
`permissions.ask` → `Edit(/pattern)`. The analysis lists each suggested
label and its matched files. Review any effect on CI, particularly gate
exemptions, before including labels in the approved publication plan.
By default suggestions are informational. With auto_labels=true and
auto_publish=true, the engine combines matching labels with the explicit
list after review and recomputes them after any correction. Check the
result before approving Gate B. At init the engine
combines base requirements with explicit `required_checks` in the flow
configuration. A malformed policy stops initialization.

`ci_commands` lists recognizable simple commands from local GitHub Actions
`run` steps and GitLab `script` blocks. `missing_local` shows commands without
a literal equivalent among the configured build, test and coverage commands.
This comparison is advisory. It includes setup and conditional commands,
does not expand matrices, evaluate shell, resolve includes or know which
paths trigger a job, and may miss tools, wrappers and dynamic commands.
No workflow command is executed. Review workflows manually for equivalent
coverage and treat any warning as incomplete analysis.

## Local notifications

A live enforced flow sends a local desktop notification on completion,
blocked execution, failed checks, manual jobs or command errors. A ship batch
of 120 or more polls also signals an unfinished CI wait when the batch ends.
The helper uses osascript or notify-send when available. OS notification
settings control delivery. No external messaging service is used. Notices
contain the branch and category, never API diagnostics or logs. Delivery is
best effort, with one marker per event and revision in .agents/deliver.
Set `"notifications": false` at intake to disable them.

For inactive worktrees run the following in a checkout of the repository.

```sh
bin/deliver watchdog --minutes 60
bin/deliver watchdog --minutes 60 --interval 300
```

The first invocation scans once and can be run by an existing scheduler.
The second stays in the foreground and scans every five minutes until stopped.
It ignores human gates, blocked and finished tasks, and fixtures. Inactivity
means no journal update during the threshold. Installation starts no daemon.
Inspect JSON results when the desktop has no notification service.

## Reconcile a GitHub publication

From a linked worktree, use `bin/deliver reconcile --dry-run` to preview and
`bin/deliver reconcile` to record. From any checkout in the repository use
`bin/deliver reconcile --all --dry-run` or `bin/deliver reconcile --all`.
Use the absolute path of the installed binary outside the plugin checkout.

Reconciliation only reads GitHub. It verifies the head, publication evidence
and local state under each flow lock. It preserves the chat session and
never commits, pushes, opens or merges requests. It can take two samples
15 seconds apart per PR without declared required checks. A preview leaves
state and metrics untouched. Applying changes updates state, progress and
metrics. `discrepancy` describes the difference found before recording.
A second unchanged reconciliation leaves the revision unchanged.

Batch scans include completed CI runs to capture later merges. They skip
unpublished, canceled-by-user, migrated, shadow, non-GitHub and pending
publication flows. Busy or invalid worktrees appear in `errors` and cause a
nonzero exit after the remaining worktrees have been checked. An active
follow-up keeps its work and receives the prior CI observation separately.

The watchdog also scans GitHub for discrepancies and emits a local alert
once per flow revision. It uses a single sample for detection and cannot
record a delivery. A tentative success appears as `confirming`. Use
`watchdog --local-only` for offline inactivity checks. The installer does
not start a background service.
