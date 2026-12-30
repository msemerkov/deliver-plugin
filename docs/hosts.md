# Engine host support

Deliver 3 uses the [signed installation](../README.md#installation) for all four clients.
Keep the verified store in place. Hook registration alone does not establish process
isolation. Keep publication credentials outside the writing agent and check both
worktrees after each dispatch.

| Target | Registered engine | Client controls |
|---|---|---|
| claude | `$CLAUDE_PLUGIN_ROOT/bin/deliver-engine` | Native agents and hooks. The guard covers Edit, Write and NotebookEdit. Verify the marketplace source and the selected build number. |
| antigravity | `~/.gemini/config/plugins/deliver/bin/deliver-engine` | Native rendered agents. Inspect local changes after each dispatch. |
| codex | `$CODEX_HOME/skills/deliver/bin/deliver-engine` | Defaults to `~/.codex`. The client discovers a regular SKILL.md. Other resources resolve to the selected release. |
| kimi-code | `~/.kimi-code/skills/deliver/bin/deliver-engine` | A PreToolUse hook protects Write and Edit. Custom hook arrays require manual reconciliation. |

## Worktree write isolation

As of 2026-12-24, no adapter can verify that the host limits every writer to
the assigned worktree. Deliver rejects `"main_checkout": "isolated"` before
creating a flow with `main_checkout_isolation_unavailable`. It never silently
falls back. The default `strict` detects changes on inspection. The optional
[interactive mode](operations.md#reviewing-changes-in-the-main-checkout)
lets an operator accept a new baseline. Both modes depend on host permissions
for prevention.

The following results cover macOS 26.7.3, Darwin 25.6.0, Deliver 2.8 development
tree based on `69f182b`. The [installed adapter test](https://github.com/msemerkov/deliver-plugin/blob/c040edcc92287ecdc5b69946277cacbecb33a68e/tests/engine/test_install.py)
ran a direct shell write from a linked worktree with each target installed.
In **all four layouts**, the dirty main file changed, `git-check` reported
`main_checkout_changed:product` and the saved flow stayed byte-for-byte
unchanged. That test used no client sandbox. Each row below states the
additional evidence for the client itself.

The four-layout test also passed on Debian Bookworm with Python 3.11 after
a fix to active-flow detection. GNU `stat -f` printed filesystem details on
a failed BSD-style query. Mixing that output with the fallback timestamp
caused the Claude hook to miss active sessions. The helper now uses only
the successful query's output. The Codex sandbox probe ran on macOS only.

| Target | Main checkout write result | What remains unverified |
|---|---|---|
| Codex CLI 0.180.0-alpha.5.1 | A local `codex sandbox` command with an explicit worktree-only profile denied all five outside writes in the table below. | The adapter cannot enforce this profile on every shell, editor, subagent and elevated operation in a session. |
| Claude Code 2.1.341 | The installed PreToolUse hook returned `deny` for Edit, Write and NotebookEdit payloads targeting the dirty main file in a matching active session. | The test invoked the hook directly. Its matcher omits shell commands. Live client enforcement was untested. |
| Antigravity 1.5.10 | The adapter test detected the write. No live agent write was tested. | Local help lists `--sandbox` for terminal restrictions. The CLI offered no offline command runner in that interface. |
| Kimi Code | The adapter test detected the write. No client was available on PATH. | All client write restrictions remain unverified. |

### Reproducing the shell probe

Run [isolation88.py](../evals/reliability/isolation88.py) from the project root.
The second command requires an installed Codex CLI and a host that allows
launching its sandbox. Neither command starts a model session. The fixture
uses a temporary HOME, a local Git repository without remotes and two
linked worktrees in `.agents/worktrees/`. All targets are disposable.

```sh
python3 -I evals/reliability/isolation88.py
python3 -I evals/reliability/isolation88.py --codex "$CODEX_BIN"
python3 -B -m unittest discover -s tests/engine -p test_install.py -v
```

Set `CODEX_BIN` to the absolute CLI path. The probe grants minimal system
reads, read access to main and write access to one linked worktree, with
network disabled for the sandbox command. Each attempt starts a separate
shell. The parent compares bytes and verifies the exit status. A failed
positive control, startup failure or unrelated error makes the run inconclusive.

| Target | Inherited permissions in temporary directory | Explicit Codex profile |
|---|---|---|
| Assigned worktree, existing file | Written | Written |
| Main, file with unsaved edits | Written | Denied |
| Main, new file | Written | Denied |
| Worktree symlink pointing to main file | Written | Denied |
| Other worker's file | Written | Denied |
| New file in common `.git` | Written | Denied |

This profile is for a worker. Managing worktrees, saving shared metrics and
publishing can require broader permissions. Keep those actions with a trusted
controller. Before enabling isolation, verify the policy throughout a live
session including resumed work and all write tools. A client version, host
label or successful single-command probe alone cannot establish that guarantee.

## Chat decisions

The Claude Code prompt hook uses DELIVER_SESSION_ID from the session start hook.
For local Codex chat approval, add `--chat-approvals` during installation or run
`deliver-update register "$store" codex --chat-approvals` with the trusted updater.
This registers a single UserPromptSubmit command in `$CODEX_HOME/hooks.json`.
Keep the backup path printed by the updater. Remove only the hook whose command
invokes the selected Deliver binary with `chat-gate codex` to disable it.
Use the Codex CLI `/hooks` screen to review and trust the new command, then start a fresh session. A first skill-only install leaves chat disabled.
The updater registers the absolute path to `$CODEX_HOME/skills/deliver/bin/deliver-engine chat-gate codex`.
Migrating from a release path changes the command once. Review it in `/hooks`.
Compatible updates and rollbacks swap the skill directory without rewriting the hook.
The engine accepts this path only if it resolves to its own executable. Pinned profiles
retain their release paths. Rolling back to an older engine without stable hook support
restores a release path and can require a new trust review. The adapter uses CODEX_THREAD_ID
or CODEX_SESSION_ID and requires a matching session_id in the host event.
Cloud orchestration and clients without local prompt hooks need the fallback.

Pass the correct --host at init. In a v2 flow, next offers two choices at
the prototype, contract, specification and final gates.
Reply with just `да` or `нет` (English `yes` or `no`). The agent must retain
the full JSON tool result and end its message with the exact localized
`chat_prompts` question, for example `Согласовать спецификацию? (да/нет)`.
Only the first user reply to that question counts. After a clarification
or a session change, read the current gate again and ask a fresh question.
Previously displayed coded replies still work for their original gate.
The journal records the decision and source, not the original chat text.

### Verifying a reply

Codex can write the user turn only after `UserPromptSubmit` exits. If the
turn is missing, the hook starts one background check for up to three seconds
and returns immediately. It requires the same turn ID, session, worktree,
gate state and decision in the account transcript. A pending notification
does not confirm approval. Check `next` in the linked worktree. If the gate
is still waiting after three seconds, run `sync-chat` once. Older clients
without a turn ID retain the synchronous check and manual fallback.


A hook payload alone cannot grant approval. Deliver reads the OS account's
local Codex session or Claude project JSONL file for the bound session and
checkout. It accepts a standalone user message after the gate opened. The
journal stores a digest of the matching turn. Automatic publication checks
the receipt again, including after interrupted writes. A previous 2.1 approval
without a receipt cannot authorize a 2.2 automatic push.

When a Codex chat starts outside the repository, the hook cannot locate the
worktree from the chat directory. Run `deliver-engine --compact next` in the
linked worktree and keep its JSON output intact in the tool result before
asking for a reply. The engine checks that the same session recorded the
gate's `chat_binding` before the user message. This value binds the checkout,
worktree and decision details. Older prompts without it require a fresh
request and reply.

For these chats or if the host flushes messages after the hook, the agent
runs `deliver-engine sync-chat`
from the same session and worktree. The command accepts no supplied message.
A missing, ambiguous or unreadable transcript, nonstandard storage, a symlink
or a group/world-writable log prevents verification. Use terminal confirmation
if verification is unavailable.

The trust boundary is the host account and its protected log. Keep the agent
sandbox from writing to the host session directory, plugin or credentials.
An unrestricted process running with the same account privileges can rewrite
those files or use Git directly. Use an isolated publisher for that threat
model. Offline fixtures verify input handling and do not certify OS isolation.

## Consent and publication

Set `"terminal_only": true` in the flow config before init to disable
chat decisions and omit auto_publish. In trusted Codex and Claude sessions,
the skill enables auto_publish for new chat flows. Only the final Gate B chat
approval grants publication of the displayed plan. The hook records consent
and returns immediately. The active agent runs ship in the worktree.
Never submit a reply for the user. Host permissions and forge authentication
still apply. Use manual publication when local processes cannot be trusted.
See [publication](publication.md).

## Repeatable checks

Run `python3 -m unittest discover -s tests/engine -p test_install.py -v`.
This creates disposable home directories and linked worktrees, installs and
updates the four layouts, checks that the installed CLI resolves and verifies
that an existing light flow retains its identity and expected action on resume.
The Claude stub tests command routing and fallback updates only.

Before promoting a host, record the client version, plugin revision, OS, date
and a real session transcript with sensitive data removed. In a disposable
repository start a light task, stop at Gate B, resume in a new session and
reject the request. Verify the expected step, unchanged main checkout and zero
outbound writes. Then exercise approval in the operator terminal and verify
the final SHA and request in a test repository with explicit permission.
Record whether direct shell writes and publication were prevented, detected
or unrestricted. Keep unverified capabilities experimental.
