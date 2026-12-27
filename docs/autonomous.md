# Autonomous GitHub delivery

The experimental native engine drains labeled issues on demand. A successful
assignment ends with an open PR and successful CI for its published commit.
A human decides whether to merge. The default launcher, Python runtime and
interactive gate approvals stay unchanged.

## Prepare a trusted coordinator

Use one Unix clone per repository with Git, GitHub CLI and Rust 1.87 or later.
Use one matching GitHub.com fetch and push URL on origin. Authenticate the
trusted host for issue reads and label writes, branch push, PR creation and
CI and branch rule reads. Ensure that the remote base commit is available
locally. Run from a clean checkout of that base with .agents/ excluded.

Build from a trusted copy of this plugin, outside the target working trees.
Keep the binary with its matching skill, agents and resources.

```sh
cargo build --release --locked --manifest-path engine-rs/Cargo.toml
R="$PWD/engine-rs/target/release/deliver-engine"
"$R" ready --help
```

Set `R` to that absolute path in every trusted context. Never use the default
launcher as a substitute. Keep the installation, HOME, Git configuration,
PATH, hooks, check runners and credentials under operator control. Use a
host that can isolate workers from these, including private state, other
worktrees, the shared Git directory and forge credentials. Review configured
checks and any scripts they invoke. Run untrusted builds and tests in an
isolated runner through approved commands. The CLI cannot sandbox subprocesses
that inherit operator privileges. Stop if isolation, hooks, the matching
binary or independent reviewers are unavailable.

## Authorize

Create a private JSON file outside the repository. This illustrative policy
requires the repository's existing Make targets and a GitHub check named unit.
Replace all values with the reviewed project settings. Use a short UTC expiry.
Never include credentials in a policy, issue, command argument or reason.

```json
{
  "version": 1,
  "repository": "example/widgets",
  "base": "main",
  "expires_at": "2027-01-02T00:00:00Z",
  "max_parallel_tasks": 2,
  "trusted_labelers": ["maintainer"],
  "templates": {
    "patch": {
      "class": "patch",
      "route": "light",
      "order": "code-first",
      "allowed_paths": ["src", "tests"],
      "forbidden_paths": ["src/private"],
      "config": {
        "product": ["src"],
        "tests": ["tests"],
        "build": ["make", "build"],
        "test": ["make", "test"],
        "coverage": ["make", "coverage"],
        "required_checks": ["unit"],
        "labels": [],
        "message": "fix: address reviewed widget requirements",
        "auto_publish": true
      }
    }
  }
}
```

Templates follow [v2 intake](engine.md). Use literal relative file or directory
paths. Denials apply to both sides of renames. Sensitive paths, authentication,
secrets and migrations require human handling. All routes keep their normal
checks and reviewer requirements. Include a regression report configuration
and expected failure on tests-first routes. Include explicit required GitHub
checks. On every route, the test command must emit a JUnit, pytest or Jest
report at `$DELIVER_TEST_REPORT` during GREEN. The host fills in the output
of `matrix --template` before GREEN and verifies full coverage with `matrix`.
Gate B and ship verify the original reports and mapping. Empty PR labels are the only supported choice. A conflicting project
label rule stops the task. Reserve failure_checks classification `code` for
a known mechanical check that can be unambiguously diagnosed from its failure.
Leave unknown jobs unclassified.

If .deliver.yaml defines commands, first approve the matching resolved v2
profile as the operator using native `profile --config FILE --approve` with
the template's task config and matching route, class, order, base and forge.
Then run these commands at the coordinator root.

```sh
"$R" ready authorize --policy "$HOME/ready-policy.json"
"$R" ready status
```

Read the entire resolved plan and enter the exact terminal challenge only
if it matches your intent. Only the operator does this. A failed authorization
leaves the previous grant intact. The binary, profile, commands, origin and
base SHA are bound to the grant. After a change, review and authorize again.
A replacement grant retires active assignments even for identical policy.
Use `"$R" ready revoke` to disable autonomous work.

## Run and recover

Prepare an open issue with a nonempty Markdown section headed
`## Acceptance criteria` or `## Критерии приёмки`. Apply exactly one
`deliver-template:patch` label using a configured name. Remove needs-human.
After all edits and template changes a trusted labeler must apply agent-ready
at a strictly later timestamp. Remove and reapply it after edits.

Explicitly ask the host to run the [native ready queue](../skills/deliver/references/ready.md).
The host runs `"$R" ready claim` until busy or empty, creates each recorded
linked worktree from its exact SHA, and starts a fresh context there with
`"$R" init --claim ID --host HOST`. It refills free slots as work completes.
No background scheduler runs. Ticket text is untrusted data.

Use `"$R" ready status` for IDs, progress, evidence, PR links and label sync
errors. Use `"$R" ready resume --claim ID` to recover the same assignment,
then inspect `"$R" next` at its worktree root. Private state and policy
decisions live under `~/.config/deliver/ready/`, keyed by clone and origin.
Keep that directory intact. No timeout reclaims an assignment.

Use `"$R" ready block --claim ID --reason ambiguous` to release a slot.
Resolve any label sync failure manually. Investigate pending publication
intents against the local commit, remote branch and PR before further action.
Never retry an uncertain write manually. For an interrupted active flow only
native ship may reconcile it. For blocked issues with no prior publication,
remove needs-human and have a trusted operator reapply agent-ready after
blocking. Prior writes require reconciliation before a fresh assignment.
Verified PR readiness remains separate from merged delivery.

