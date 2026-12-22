# Publication and recovery

The engine treats publication as three operations with durable checkpoints.
The caller holds the flow lock, obtains operator authority, supplies the approved
snapshot function and persists the current state whenever `save()` runs.
The shared publisher rechecks Gate B and the worktree before it writes.

## Forge adapters

[The publisher](../lib/deliver_engine/publish.py) owns approval binding,
commit, push, request intent and recovery. Each adapter implements `lookup`,
`create`, `labels` and `observe`. Only `create` receives the write command
runner. Select the adapter with `--forge` at intake.

| Capability | [GitHub](../lib/deliver_engine/github.py) | [GitLab](../lib/deliver_engine/gitlab.py) |
|---|---|---|
| Find or create an open same-project request and verify labels | PR via gh | MR via glab |
| Required checks on the pushed SHA | Check runs, commit contexts and branch rules | Current jobs in the latest matching MR pipeline |
| Concurrent runs and retries | Actions cancellation evidence and grace polls | Superseded jobs excluded by GitLab, current IDs rechecked |
| Observe CI without another publication | Supported | Supported |
| Merge status, automatic CI refresh on resume and batch reconciliation | Supported | Use explicit CI polling, merge status stays unverified |
| Automatic retry of transient API reads | Selected reads only | No automatic retry |

## Durable checkpoints

| Operation | Evidence recorded before the call | Recovery after an interruption |
|---|---|---|
| Commit | Original parent and staged tree | Accept HEAD only with the expected parent and tree |
| Push | Exact local commit and destination branch | Check the branch through `git ls-remote` |
| PR/MR | Pushed commit, source and target branch | Require one same-repository open request for that head |

An unresolved intent stops with a diagnostic when the expected result cannot
be observed. Check local history, the index, remote branch and open requests.
If the forge is eventually consistent, repeat observation after it catches up.
If the operation never happened, an operator can complete it manually with the
approved changes and resume. Avoid deleting the checkpoint. Reconcile does not
force-push, undo a commit, reset the index or repeat an uncertain external write.

Use an isolated linked worktree with one matching fetch and push URL for
`origin` and the forge CLI pointed at that repository. Exclude credentials
from repository URLs. Fork-based workflows, merged-results pipelines with a
synthetic SHA and repositories with custom publication steps need separate
operator verification. A process with direct Git or filesystem write access
can bypass this protocol. Grant only the permissions needed for the selected mode.

The chat Gate B code binds the snapshot and publication plan, including a
digest of origin, both branches, forge, message and labels. The journal records
the plan. The ship command checks it before writing. Requested labels are
passed on creation and verified on the matching PR/MR. A pre-existing request
missing labels needs reconciliation. Correct its labels and resume ship at
the current revision. The engine never recreates a confirmed request.

Each poll observes the recorded PR/MR and pushed SHA. A changed request head
or unavailable API blocks success. GitLab selects the highest pipeline ID
matching the SHA and verifies [required jobs](ci.md#gitlab-required-jobs). GitHub combines the PR rollup with Actions runs for the
same SHA, branch and pull_request event. For simultaneous cancellations follow the
[PR evidence rules](ci.md#concurrent-cancellations-and-pr-checks). External checks remain independent. A newer
run absent from the rollup keeps the observation pending. The engine
rechecks the head before accepting Actions success. Truncated run lists
(100 or more runs) require inspection. An empty check list remains pending.
During ship, an isolated GitHub cancellation gets two more polls at 15 second
intervals to allow a replacement after labeling. Persistent cancellation
keeps the task open. Resume rechecks GitHub without publishing again. These observations cannot predict
checks that the forge has yet to schedule. Keep required checks configured
on the forge. A new approved push needs a new SHA and observation.

## Reproduce the offline tests

```sh
python3 -m unittest discover -v -s tests/engine -p test_e2e.py
```

The test uses a real local bare Git remote, a dirty main checkout and a linked
worktree. Only the file transport is enabled. User approvals, role outcomes
and forge CLI responses are simulated. The route matrix exercises the core
and publisher in process. Crash tests interrupt calls on either side of a
write and reload the last checkpoint. Run the separate CLI and storage tests
for locking, persistence and host integration. Passing this simulation does
not certify a real authenticated GitHub or GitLab installation.
