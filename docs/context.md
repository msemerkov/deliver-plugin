# Deliver v2 task context

Use the trusted engine executable `$D` from the [operator guide](engine.md)
at the root of a linked worktree in enforce mode. Keep one task per worktree.
A fresh chat avoids carrying unrelated task history into the next flow.

## Continue in another session

Run `"$D" handoff | jq .pointer` and give that small JSON object to the new
session. It identifies the worktree, flow ID, revision and local handoff
path. Keep paths and task information private. Record relevant decisions
in the task's plan or spec through the normal workflow before switching.
Unrecorded chat decisions do not transfer automatically.

In the new session verify the intended worktree and compare the pointer
with live `next` before using it. If the flow differs, stop. For a newer
revision discard the stale brief and inspect current progress. Follow
the [resume procedure](engine.md), including its CI behavior, then run
`next`, regenerate `handoff` and use `preflight` before dispatch. Gate
decisions still belong to the engine. A handoff never serves as approval.

## Dispatch

Run `"$D" handoff --role implementer` at implementation time. The default
role is `orchestrator`. The current step determines which of `tester`,
`implementer`, `spec-reviewer`, `correctness-reviewer` and `code-reviewer`
are available. Worker briefs require matching worktree evidence. Each
successful command writes a private JSON file under
`.agents/deliver/handoffs/<flow_id>-<revision>-<role>.json`. Regenerating
a brief replaces that file. Keep the revision and snapshot in the dispatch.

Give each independent worker the JSON or its path, any necessary task
constraints and instructions to read the role file, profile, applicable
repository rules, spec and contracts. Keep the configured role, model,
permissions and reviewer independence. Select `fork_turns="none"` when
the host supports it. The CLI cannot change the host session or enforce
history isolation. If unavailable, send the brief to a fresh worker
through the host's supported mechanism.

Use the supplied paths to inspect the actual change and tests. Respect
the role's write scope and read-only files. Reviewers use the exact
report path and fields provided. Prior reports and snapshots can guide
a follow-up review. If missing, inspect the complete change. Resolve any
missing required inputs before proceeding. Check the original logs
whenever needed. The brief excludes file bodies and command arguments.

## Optional source reads

```sh
"$D" read --consumer worker-1 src/service.go
"$D" read --consumer worker-1 --refresh src/service.go
```

Choose a distinct consumer ID per actual context, including separate
reviewers. Use letters, digits, dot, underscore or hyphen, up to 128
characters. The engine rereads each file locally and compares SHA-256
digests within this flow, host session and consumer across revisions.
The private `reads-*.json` cache stores hashes only. An unchanged result
omits the text. After compaction, interrupted output or context loss,
force a full read with `--refresh` or read the original directly. Cache
hits never substitute for required reads, independent review, evidence,
checks or CI.

Use explicit relative paths to tracked or nonignored Git files. The
private Deliver directory permits only `profile.md`, `spec.md` and
`plan.md`. The helper rejects symlinks, hard links, common credential
filenames, binary or non-UTF-8 data and files over 512 KiB. Filename
filters cannot detect every secret. Select only suitable inputs and
use targeted excerpts from large originals.

## Context budget

Both commands accept a positive `--budget` and optional nonnegative
`--used` token count from the host. The default is 60,000 for orchestrator
handoffs and 40,000 otherwise. Missing usage remains unknown. The
`context_budget.estimated_tokens` heuristic counts roughly one token per
three UTF-8 bytes of JSON plus, for handoffs, role, profile, spec and
contract files. It excludes later work and may differ from actual model
usage. When the estimate plus supplied usage exceeds the limit,
`context_budget_exceeded` suggests switching sessions or narrowing
optional reads. It neither truncates output nor changes mandatory checks.
