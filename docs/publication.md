# Publication and recovery

The engine treats publication as three operations with durable checkpoints.
The caller holds the flow lock, obtains operator authority, supplies the approved
snapshot function and persists the current state whenever `save()` runs.
The adapter rechecks Gate B and the worktree before it writes.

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
can bypass this protocol. Restrict credentials to the operator environment.

Each poll observes the recorded PR/MR and pushed SHA. A changed request head
or unavailable API blocks success. GitLab selects the highest pipeline ID
matching the SHA, and GitHub inspects the head and check rollup in one query.
An empty check list remains pending. These observations cannot predict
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
