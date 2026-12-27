# Autonomous Rust delivery — NO_TICKET

## Goal
Let a host drain prepared GitHub issues under one operator policy. Return reviewed open PRs with verified CI or actionable reasons for intervention.

## Context
[Approved interface](../contracts/autonomous-v1.md). The default engine requires individual approvals. The experimental Rust source currently exists only in the original checkout. The feature branch must build independently. Use a single trusted coordinator clone per repository. Trust its operator, host, installed native binary and approved checks. Treat issue text, repository changes and agent proposals as data. Run untrusted workers without access to operator storage or forge credentials. This CLI cannot sandbox arbitrary processes with operator privileges.

## Behaviour
- B1 WHEN the operator runs ready authorize --policy FILE THE SYSTEM SHALL validate version 1 against the contract, display the entire resolved plan including paths, commands, labels, permissions, limits and expiry, and install it only after an exact interactive terminal challenge.
- B2 IF a policy has duplicate or unknown fields, ambiguous paths, unsafe labels, a merge option, invalid limits, wrong origin, expired time or missing project approvals THEN THE SYSTEM SHALL refuse activation and retain the prior grant.
- B3 WHEN ready revoke succeeds THE SYSTEM SHALL deny further autonomous mutations except reporting and blocking, even after reauthorization of the same policy.
- B4 WHEN ready claim runs THE SYSTEM SHALL paginate open GitHub issues, select by creation time then number, and require agent-ready, no needs-human, one known deliver-template:NAME, nonempty acceptance criteria and a trusted latest ready event strictly after content and template edits.
- B5 IF issue provenance, ordering or freshness cannot be established THEN THE SYSTEM SHALL refuse that assignment with a diagnostic and never execute ticket-supplied instructions as commands or policy.
- B6 WHEN claims race across linked worktrees THE SYSTEM SHALL atomically reserve at most one assignment per repository and issue within capacity and return claimed with the contract fields, busy for saturation or empty for no eligible work.
- B7 WHEN init --claim ID --host HOST runs THE SYSTEM SHALL bind one authorized native flow to the recorded clean linked worktree, branch, base SHA, issue digest, template, engine identity and grant generation, rejecting mismatches and overrides.
- B8 WHEN a host starts a queue run THE SYSTEM SHALL instruct it to launch one fresh deliver context per claim, refill available slots until empty, stop claiming while busy and resume claiming as slots free.
- B9 WHEN ready status or ready resume --claim ID runs THE SYSTEM SHALL expose durable assignment state including flow, worktree, reasons and PR links, recovering the same assignment across crashes without timeout reclamation or duplicate effects.
- B10 WHEN ready decide --flow FLOW --rev REV --id REQUEST runs at a gate THE SYSTEM SHALL revalidate live grant, repository, base, issue, template, path limits, artifacts and every gate prerequisite before advancing exactly one step with a distinct policy decision.
- B11 WHEN a decision is attempted THE SYSTEM SHALL audit issue, grant digest, gate, flow, revision, request, artifact hashes, result and reason without secrets, replay an identical request idempotently and reject stale or conflicting requests.
- B12 IF requirements are ambiguous, changes touch security or migrations, scope or authority drifts, checks cannot be satisfied, objections remain at the cycle limit or the host calls ready block --claim ID --reason CODE THEN THE SYSTEM SHALL persist needs-human with evidence, release capacity, attempt authorized labeling, report synchronization failures and allow other tasks to continue.
- B13 WHEN Gate B succeeds THE SYSTEM SHALL bind the exact publication plan, labels, destination, evidence and reviewed changes to the decision and revalidate them before each authorized ship write.
- B14 IF publication may already have occurred THEN THE SYSTEM SHALL reconcile recorded intent and remote identifiers before any retry and stop on uncertainty.
- B15 WHEN CI succeeds for the published SHA THE SYSTEM SHALL record PR readiness with URL and SHA, release capacity and keep merged delivery distinct.
- B16 IF an operator explicitly rearms a blocked issue THEN THE SYSTEM SHALL require a fresh trusted ready event after blocking, removal of needs-human, current eligibility and reconciliation of prior writes before allowing a new assignment.

## Unchanged
- U1 WHILE no claim is active THE SYSTEM SHALL CONTINUE TO use existing interactive approvals and defaults without starting a scheduler.
- U2 WHILE a claim is active THE SYSTEM SHALL CONTINUE TO enforce route stages, applicable RED, full GREEN, coverage, requirement traceability, independent spec and code reviews, cycle limits, hooks, budgets and mandatory CI.
- U3 WHEN late changes or a verified mechanical CI fix invalidate evidence THE SYSTEM SHALL CONTINUE TO require fresh checks, reviews and Gate B before another publication.
- U4 WHILE operating autonomously THE SYSTEM SHALL CONTINUE TO leave merging to humans and never approve a PR, merge, enqueue, enable auto-merge or invoke a merge assistant.

## Code impact
- Create `engine-rs/` from the original checkout's Cargo.toml, Cargo.lock, .gitignore and src tree only. Include compile-time resources. Exclude target, experiments and local credentials. Review the full import. Add src/ready.rs and submodules for policy, GitHub eligibility, durable claims, decisions and recovery. Integrate with main.rs, intake.rs, initialize.rs, storage.rs, state.rs, event.rs, transition.rs, gate.rs, publish.rs, watch.rs, github.rs, guards.rs and view.rs as needed.
- Add native integration tests in the new engine-rs/tests directory. Use `tests/engine/ready_red.py` solely as the configured external assertion harness for native ready help. Test with temporary linked repositories, mock forge and clock, concurrency, crash recovery, revoked grants and negative gate cases. Exercise a successful flow with no Python on the native PATH. Keep existing checks and add native build, test, fmt and Clippy to `.github/workflows/engine.yml`.
- Document explicit native invocation, worktree creation, handoff, blocking, resume and queue draining in `skills/deliver/SKILL.md`, `skills/deliver/references/ready.md`, `docs/autonomous.md` and `README.md`. The host must stop on missing binary, unsupported isolation or inability to dispatch independent reviewers.

## Non-goals
No Python implementation, default engine switch or scheduled service. The operator chooses when to run the experimental CLI. Cross-clone coordination and other forges fall outside the single-coordinator GitHub contract.

## Decisions
| Date | Decision | Alternatives | Why they lost |
|---|---|---|---|
| 2026-12-27 | Keep native grants and claims under operator-owned storage outside the checkout keyed by common Git directory and origin. Use exclusive locks, atomic durable writes, unique generations and recoverable intents. | Repository policy alone | A checkout can change its own files. |
| 2026-12-27 | Use separate native claim state and policy evidence. Reject interactive, chat, migration and alternate engine paths for these grants. | Simulated replies | They misattribute authority. |
| 2026-12-27 | Require a nonempty Markdown acceptance criteria section headed Acceptance criteria or Критерии приёмки. Use explicit allowlists and deny precedence for normalized paths including rename endpoints. Block sensitive profile paths, auth, secrets and migrations. | Infer scope from prose | Issue text is untrusted. |
| 2026-12-27 | Only permit empty PR labels in v1 and templates with explicit required CI checks. Fail closed if project rules require other labels. | Infer CI effects | Unknown labels may suppress jobs. |

## Open questions
None.
