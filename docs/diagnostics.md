# Local diagnostics

Set D to the absolute path of the [installed engine](hosts.md) and run
`"$D" doctor` from the checkout being diagnosed. Check `local_tools`,
`client_ready` and `publication_ready` separately. The command checks the
engine, skill, Git, origin URLs and chat integration. For Codex it verifies
the installed skill copy, engine link and prompt hook registration. In a
Claude plugin environment it checks the hook manifest and session. A
registered hook still needs to be trusted and dispatched by the client.
Codex can run with terminal approvals when the optional hook is absent.
A conflicting, malformed or untrusted registration requires attention.

When invoking the release binary directly, use `doctor --host kimi-code`
or `doctor --host antigravity` to check the selected adapter. Their usual
installed paths select the host automatically. For Claude, run the check
in a plugin session with `CLAUDE_PLUGIN_ROOT` and `DELIVER_SESSION_ID` set
by the client. A cached copy must match the installed plugin and include
an executable engine.

For github.com and gitlab.com, the engine selects the host from the origin URL.
It runs `gh auth status --hostname github.com` or
[`glab auth status --hostname gitlab.com`](https://docs.gitlab.com/cli/auth/status/)
with a 12 second timeout and discards stdout and stderr. This
may contact the forge. A successful account check does not establish write
access to the current project. For a self-hosted forge verify credentials
separately. The diagnostic never prints the remote URL or credentials.
Only exact public host names in a supported URL or Git's scp-style syntax
trigger that probe. Ambiguous credentials, malformed ports and forge names
embedded in another host's path leave forge access unknown.

Run `"$D" status --all` from any checkout of a repository to
list its nonterminal v2 tasks, including blocked tasks. It checks each state
file independently and returns a separate `errors` list. Legacy entries have
limited fields and need manual verification. The command does not poll CI,
change sessions or repair any files.

## Independent readiness signals

Use `deliver doctor --host HOST` for the installed client's health. To check a
project, run its verified `deliver-engine doctor --host HOST` **from the root
of the checkout**. The updater runs its checks outside the project. Its
client report cannot establish project access or local build requirements.
For Codex, `codex_hook.scope` is `release` and `codex_hook.cwd` identifies the
directory used by the updater. Even a trusted result there applies only to
that directory. Run `deliver-engine doctor --host codex` from the checkout
to verify the project's actual hook registration and trust.

The engine keeps the existing `ok`, `checks`, `authentication`, `local_tools`,
`client_ready` and `publication_ready` fields. The following signals are
independent. A missing project tool does not imply a failed client login.

| Field | What it establishes |
|---|---|
| `local_tools` | Git and the local engine are executable. |
| `client_ready` | The selected adapter passes installation and hook checks. |
| `model_login.status` | `signed_in` for a recognized Codex account, `signed_out` for an explicitly absent required account, otherwise `unknown`. |
| `forge_access.status` | `authenticated`, `auth_failed`, `cli_missing` or `unknown` from the detected forge and CLI exit status. `auth_failed` can include a connection error. `write_access` remains `unknown`. |
| `project_tools.status` | `available` or `missing` for the first executable of each check in `.deliver.yaml`. `checks` maps check IDs to booleans. Missing check definitions or an invalid profile give `unknown`. |

For a configured Codex CLI, the diagnostic reads `account/read` with
`refreshToken=false` and reports `source=codex_account` when a result is
available. No key, account details or project command arguments are printed.
Other hosts have no account probe and report `unknown`. The diagnostic sends
no model request. It cannot establish model availability, billing or quota.
Project check commands are never executed. A launcher being executable does
not verify its dependencies or guarantee a successful build.

## Checking Codex trust after restart

1. Use the same `CODEX_HOME` and checkout as the client. Set
   `DELIVER_CODEX_CLI` to an absolute path to the trusted Codex executable.
   The doctor never starts a Codex binary merely because it appears on PATH.
2. Run `"$D" doctor --host codex`. In Codex open `/hooks`, find the
   `UserPromptSubmit` entry for `codex_hook.source` and compare the entire
   command with `codex_hook.expected_command`, including the absolute skill path (release path for pinned profiles).
   Resolve discrepancies before deciding whether to approve the hook.
   Only the user decides. Doctor never grants trust or enables a hook.
3. Restart Codex, then repeat the command from the same directory. Each
   probe starts a fresh app-server and checks `hooks/list` for that directory.
   Require `codex_hook.status=trusted` for chat approvals. A fresh probe
   observes the current trust record and cannot prove that a running session
   has reloaded it or dispatched an event.

| `codex_hook.reason` | What to check |
|---|---|
| `cli_missing`, `cli_invalid`, `cli_unconfigured` | The executable is absent, its path is unusable, or it is on PATH without an explicit trusted path. `codex_hook.cli` reports this independently of registration. |
| `not_registered` | No Deliver chat hook is configured. Terminal approvals remain available. |
| `command_mismatch`, `source_mismatch`, `conflicting_hooks`, `invalid_registration` | Check the selected profile, release path and duplicate or malformed hook entries. A Deliver `chat-gate` command with a missing or incorrect host argument also needs repair. |
| `disabled`, `modified`, `untrusted` | Check the exact entry and permissions in `/hooks`. |
| `not_listed`, `probe_failed`, `invalid_response` | Check the project scope and app-server support. No trust was established. |
| `trusted` | The enabled hook matches the expected command, event and source. |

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
replaces the installed copy. With the same CODEX_HOME use the verified
updater to run `deliver-update register "$store" codex`. Repeat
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
"$D" watchdog --minutes 60
"$D" watchdog --minutes 60 --interval 300
```

The first invocation scans once and can be run by an existing scheduler.
The second stays in the foreground and scans every five minutes until stopped.
It ignores human gates, blocked and finished tasks, and fixtures. Inactivity
means no journal update during the threshold. Installation starts no daemon.
Inspect JSON results when the desktop has no notification service.

## Reconcile a GitHub publication

From a linked worktree, use `"$D" reconcile --dry-run` to preview and
`"$D" reconcile` to record. From any checkout in the repository use
`"$D" reconcile --all --dry-run` or `"$D" reconcile --all`.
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
