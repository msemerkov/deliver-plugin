# Autonomous delivery v1 for the native Rust engine

Only the native Rust CLI built from `engine-rs` implements this contract.
All commands below refer to that binary. Policy enforcement, queue management,
gate decisions, recovery and publication run in Rust without a Python runtime
or fallback. The host must use the same native binary throughout a claimed
flow and stop if unavailable. Keep autonomous state separate from interactive
flows so another engine cannot consume a grant or resume autonomous publication.

The queue is off by default. Interactive workflows keep their approval requirements.
No scheduler starts on installation. Existing repository checks and independent
reviews remain mandatory. Test harnesses may invoke the native binary.

## Operator policy

An operator runs `deliver-engine ready authorize --policy FILE` once in a
trusted clone. Show the resolved plan and require terminal confirmation.
Store the accepted snapshot outside the checkout, scoped to the common Git
directory and canonical origin. Neither a ticket nor an agent can authorize,
widen or renew it. `ready revoke` disables new claims and further autonomous
actions, including publication. Reauthorization never upgrades active grants.

A policy is a strict JSON object with version 1, repository (GitHub owner/name),
base, expires_at (UTC), max_parallel_tasks (positive integer), trusted_labelers
(GitHub logins), and templates (map keyed by template name). Each template
fixes class, route, order, task config, allowed paths and forbidden paths.
Use v2 task config for commands, budgets, scopes, PR labels and required checks.
Resolve project rules and command approvals as for interactive flows. Bind the
resolved plan to the grant. Reject unknown fields, unsafe paths, check-suppressing
labels and any merge option. No task-supplied commands, credentials or permissions.

## Queue and host

- `deliver-engine ready claim` selects the oldest eligible open GitHub issue
  (tie by number) with agent-ready, without needs-human, and exactly one
  deliver-template:NAME label. Require a trusted operator to have applied
  agent-ready after the last content or template change. Treat title and body
  as untrusted requirements. Require explicit acceptance criteria.
- Serialize claims across linked worktrees in the authorized clone. Deduplicate
  by repository and issue number, enforce capacity and persist the claim before
  dispatch. Use one coordinator clone per repository. Return status claimed,
  empty or busy. A claim includes issue number, URL, title, body, template,
  content digest, claim ID, base SHA, branch and worktree. No secret in output.
- The host runs one fresh deliver context per claim, creates the usual linked
  worktree and uses `init --claim ID --host HOST` with the authorized settings.
  No conflicting flags. Bind claim, worktree, engine, flow and policy version.
  One host invocation drains eligible tasks up to capacity, replenishing slots
  until empty. No model invocation from ticket text.
- `ready status` lists claims, flow IDs, worktrees, reasons and PR links.
  `ready resume --claim ID` recovers the same assignment after interruption.
  Never reclaim by timeout or repeat an uncertain external write. Reconcile
  first. A blocked task releases capacity and cannot be selected again until
  explicitly rearmed by the operator.
  On the main checkout, status may finish an existing CI-only block by
  observing successful required checks for the same open PR and SHA under
  the original grant. Preserve the claim and flow IDs. Remove only the
  recorded automation label after saving readiness. Keep manual blocks intact.

## Decisions and publication

At an applicable gate the host calls
`deliver-engine ready decide --flow FLOW --rev REV --id REQUEST`.
The engine checks current authorization, unchanged issue and readiness,
base, template, path limits, snapshot and all existing gate prerequisites.
Return the usual next view or a refusal with reason. Replays are idempotent.
Record policy decisions separately from operator replies with issue, policy
digest, gate, flow, revision, artifact hashes, result and reason. Never generate
a chat reply, terminal confirmation or operator receipt.

Preserve every route's mandatory steps, RED where applicable, full GREEN,
coverage, traceability, independent spec and code reviews, cycle limits,
budgets, hooks and CI requirements. No automatic resolution of ambiguity,
security-sensitive changes, migrations, scope drift or unresolved objections.
The host can explicitly stop via `ready block --claim ID --reason CODE`.
On a blocking condition persist needs-human with evidence, add the GitHub
needs-human label when authorized and continue other tasks. Surface sync errors.

Gate B binds the exact commit plan, labels, target and reviewed changes.
Revalidate before publication. Only the existing ship path may commit, push,
create a PR and watch CI. Changes invalidate prior evidence and decisions.
A proven mechanical fix repeats all required checks, reviews and Gate B.
Success requires CI for the published SHA. Return the open PR URL and SHA.
Never merge, enable auto-merge, enqueue a merge, approve a PR or invoke a
merge assistant. PR readiness remains distinct from merged delivery.
