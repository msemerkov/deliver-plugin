# Deliver v2 task context

Use the trusted engine executable `$D` from the [operator guide](engine.md)
at the root of a linked worktree in enforce mode. Keep one task per worktree.
A fresh chat avoids carrying unrelated task history into the next flow.

## Current step instructions

Read `"$D" --compact next` in the linked worktree. The `instructions` object
also appears in full output, `resume`, transition results and the orchestrator
handoff. It describes the current revision and is generated on demand.

| Field | How to use it |
|---|---|
| `goal` | Work to complete now, including stops and repeat reviews |
| `path`, `section` | Absolute Markdown path and heading in the installed guide |
| `required_roles` | Required participants for this step. The engine runs `deliver-spec-linter` itself. |
| `required_evidence` | Results to obtain or verify before proceeding |
| `actions` | Same events as `expected`, including restrictions from budget and Gate B evidence |

In enforce mode, start with the installed SKILL.md and references/intake.md.
Read references/setup.md after intake confirmation. Then open the file in
`instructions.path` for the current step. The orchestrator handoff includes
that file in its size estimate. Codex and Kimi Code install references/
beside SKILL.md at the skill root. Claude Code and Antigravity expose both
under skills/deliver/. Legacy uses docs/legacy-workflow.md exclusively.

On light the orchestrator writes directly. On other routes assign the
current writer only, even if both implementation and test corrections are
pending. Run all required reviewers independently. At a gate the operator
decides. A blocked Gate B requires evidence recovery before approval.
On a budget pause, read the diagnostic in `next`. Handoffs remain suspended.
Terminal steps have no actions. Always use the live engine to validate an
event. A saved instruction cannot authorize a transition.

For a worker, `instructions.path` points to the complete role file.
The brief lists only that role, its task and the artifacts to return.
`actions` is empty and `expected` is absent. Keep the full private brief at
`pointer.handoff_path` available for scope and report details. The compact
response includes the pointer and instructions. Send only the worker's own
pointer when delegating.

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

## Instruction checks and responsibilities

| Scenario | Engine guarantee in enforce mode | Agent responsibility |
|---|---|---|
| Dependency updates | The writer guard checks the observed diff against configured paths. Nested tests are reserved for the tester. Both writers must preserve specs and contracts. | Predict what the package manager will rewrite. Stop before a command crosses scopes. Explain necessary changes to the other owner. Review whether the change is mechanical and justified. |
| Repeat RED | After invalidation of accepted RED or a change to the tested scope, a recheck must reproduce the target failure on the original base. Missing proof prevents progression. | Verify that the assertion exercises the defect. Inspect the recheck log and preserve the original evidence. |
| Required checks | Failed or skipped required checks prevent a successful GREEN. Optional failures are reported separately. | Confirm required commands at intake, inspect output and report gaps. Resolve failures with the assigned owner and rerun checks. |
| Gate B | Evidence blockers remove approval. Automatic publication requires a verified chat decision bound to the current plan. A manual approval does not grant automatic publication. | Show the exact plan and label effects. Wait for the operator. Never submit the decision or enter a terminal challenge. |

A guard checks snapshots at workflow boundaries. It cannot prevent every
shell side effect, infer intent or prove who edited a file. The host and
orchestrator must isolate workers and preserve independent review.

The [route tests](../tests/engine/test_instructions.py) check headings, role
identities, permissions and guide fields including retries and stops.
The [instruction tests](../tests/engine/test_instruction_contract.py)
parse CLI examples without executing them. They compare the **Enforce write
scope** tables in both writer files with the actual guard on nested paths.
Each table must list product, tests, specs, contracts and outside once.
The tests deliberately reverse both an allowed and a denied edit.
The engine never loads these tables as authorization.

When changing instructions, review the prose against the table above and
the [RED](../tests/engine/test_regression.py), [local check](../tests/engine/test_local_checks.py)
and [publication](../tests/engine/test_chat.py) scenarios. Check who acts,
which artifacts can change, which command runs and when to stop. Resolve
semantic differences in review. CI checks the structured examples only.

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
contract files. Orchestrator estimates also include the current step guide.
It excludes later work and may differ from actual model
usage. When the estimate plus supplied usage exceeds the limit,
`context_budget_exceeded` suggests switching sessions or narrowing
optional reads. It neither truncates output nor changes mandatory checks.
