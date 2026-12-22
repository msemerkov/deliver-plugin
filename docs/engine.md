# Deliver engine v2 · operator guide

The engine is opt-in. The default for new work remains the
[legacy workflow](legacy-workflow.md). Run on macOS or Linux with Git, Bash,
jq and Python 3.9+. Use a trusted plugin installation outside the project
being edited. Set `D` to the absolute path of its `bin/deliver-engine`.
All commands below run at the root of a linked worktree. The plugin
still defers to the project's own deliver skill when one exists.

## Start and roll back

Run `"$D" set-default enforce` to select v2 for this user, or
`"$D" set-default legacy` to roll back new work. The preference is stored in
`~/.config/deliver/engine-mode.json`. The `DELIVER_ENGINE` environment variable
overrides that preference for new tasks in a single host. The CLI
`mode` reports the effective choice. A v2 worktree stays on v2 regardless
of that environment change. Keep the compatible installation until all
active flows have completed. Invoking `init` directly explicitly creates
a v2 flow. It never replaces existing state.

After user intake, fetch the base, create a clean linked worktree and
ignore .agents/deliver and worktree directories through the common Git
info/exclude file. Store the human-readable profile and confirmed light
plan in .agents/deliver/profile.md and .agents/deliver/plan.md. Example
.agents/deliver/config.json for a Python bug fix:

```json
{
  "product": ["src/slug.py"],
  "tests": ["tests/test_slug.py"],
  "build": ["python3", "-m", "py_compile", "src/slug.py"],
  "test": ["python3", "-m", "unittest", "discover", "-s", "tests"],
  "coverage": ["python3", "measure.py"],
  "expected_failure": "hello---world",
  "timeout": 600,
  "auto_publish": true,
  "labels": [],
  "message": "fix: normalize repeated spaces"
}
```

Use actual agreed commands for the repo. Each command is an argument array
and executes with the caller's permissions. Do not copy untrusted commands
or place credentials into the profile. Test is required. Omit build or coverage
only when the project has no such check. Coverage must exit nonzero below
threshold. Build products and caches must be ignored or external. The
tests-first marker must identify the expected failure in test output.

Product and test scopes are exact paths or directories relative to this
worktree. Keep them separate. List test paths within broader source folders
explicitly. For non-light workflows `specs` is an array of files defaulting to
`[".agents/deliver/spec.md"]`. For major projects with an archive, use the
final repository spec path from the start. Use `spec_mode` of `lightweight`
(default) or `repo-workflow`. Contract-first also requires `contracts` listing
the actual interface files. Scope, class, base and order are fixed at intake.

```sh
"$D" init --base main --diff-base origin/main --forge github --host codex \
  --route light --class patch --order tests-first --config .agents/deliver/config.json
"$D" next
"$D" preflight
```

Base is the destination branch. The engine resolves diff-base to an immutable
commit. Host values include claude, antigravity, codex and kimi-code. Use
`--data-class fixture` or `--data-class eval` for non-live runs.

## Action protocol

1. Use the latest returned view or read `--compact next` for the expected
   event, reason and request coordinates. See [grouped checks](operations.md)
   for RED, GREEN and CI and [handoffs](context.md) for fresh workers.
   `status` returns the full local state, including file names and commands.
   Neither writes files. Use worker `handoff` or `preflight` before assigning work. It checks the
   branch, both checkouts and the prior snapshot. Review partial edits after
   interruption instead of dispatching a second writer.
2. Perform only the current [action](engine-routes.md). Preserve the index
   and HEAD. Review untracked files explicitly. Submit the action with the
   exact flow and revision returned before dispatch. Example for the red step:

   ```sh
   "$D" event red --flow "$flow" --rev "$rev" --id "red-$rev"
   ```

   Use a unique event ID for each distinct request. Retry an uncertain call
   with the same arguments. Stale revisions fail. Duplicate requests return
   current state with `duplicate=true`. Inspect the resulting step even on
   exit code zero. A recorded test failure is a successful transition.
3. For red and green the engine runs commands itself. Inspect last_checks and
   the local logs. For review steps use the map in reports. Each agent writes
   its assigned JSON file with reviewer set to the exact role, and copies
   all report_fields into the root. The engine supplies the linter report.
   Check the individual reports and merged result before showing the gate.
4. Review the requested artifact independently. When next returns
   [chat_replies](hosts.md#chat-decisions), send just one displayed choice
   in that chat. Check next for the recorded transition before proceeding.
   Otherwise the operator runs one of these commands in a separate terminal
   and types the short challenge shown there. Both paths check the current
   flow, revision, gate and snapshot.

   ```sh
   "$D" event approve --flow "$flow" --rev "$rev" --id "approve-$rev"
   "$D" event reject --flow "$flow" --rev "$rev" --id "reject-$rev"
   ```

   Never delegate a decision or terminal input to a model. After any late authorized edits
   submit `invalidate` to repeat checks. Resolve unexpected edits first.
   A changed light plan requires a new intake. Do not edit the state file.
5. For chat publication, set auto_publish at intake with --forge, a commit
   message and the requested existing labels (unique names without commas).
   Present publication_plan before Gate B, including effects on CI. Only a
   matching Gate B chat approval authorizes automatic writes. On publish with
   auto_publish=true in next, immediately run the following command, also
   used to resume ci with the latest revision.

   ```sh
   "$D" ship --flow "$flow" --rev "$rev"
   ```

   Each batch observes CI up to 120 times at 15 second intervals. Use --polls
   1 through 240 to adjust. Continue active checks with the latest revision.
   Only step=done indicates success. Inspect missing checks and any other
   outcome. Existing approvals without a bound plan, terminal approvals and
   flows with auto_publish omitted keep manual publication. Verify with

   ```sh
   "$D" event published --mr-id "$number" --flow "$flow" --rev "$rev" --id "verify-$rev"
   ```

   Only in a trusted operator environment with a reviewed message and explicit
   authorization may the operator omit --mr-id and confirm interactive
   [publication](publication.md). The agent must never invoke that form.
   Submit `ci` for one observation at a time, with a fresh ID and revision.
   On API errors, timeout or manual jobs keep the state and inspect the forge.
   Stop on non-mechanical failures. A follow-up change requires fresh evidence
   and approval. Infrastructure, flaky and unknown failures stay at ci.
   Use `event fix_ci` with the usual flow, revision and ID after diagnosing
   a code defect. A second confirmed code failure blocks the workflow.
6. `resume` refreshes the session and derived progress. At ci in native
   GitHub enforce flows it also records one fresh observation for the
   published SHA. Success closes the flow and updates metrics. During a
   follow-up it reconciles the previous PR. Only an unchanged published
   tree without corrective work can return to ci or done. Otherwise inspect
   previous_ci. Resuming a checkpointed chat publication can complete
   authorized writes after verifying the host receipt and remote evidence.
   Ambiguous writes require manual inspection. See [CI policy](ci.md) and
   [diagnostics](diagnostics.md). A repeated
   resume of a finished task only refreshes projections. Submit `abort` on
   explicit cancellation. A pending external write needs reconciliation first.
   Terminal records are retained for diagnosis and marked done in progress.
   Back up wanted local artifacts before approved worktree removal.
   [Local metrics](reliability.md) remain in the common Git directory.

## Recovery, comparison and limits

- Each update takes a worktree lock, checks the revision and atomically replaces
  state.json with its embedded journal. A failed projection can be rebuilt with
  resume. Preserve damaged state for diagnosis. Checksums detect accidental
  changes. They cannot establish who wrote a file.
- To migrate v1 explicitly, invoke `migrate --config .agents/deliver/config.json`
  with any missing intake flags. The original is retained as state.v1.json.
  Supply `--from-step gate_b` only after resolving an ambiguous label. Unbound
  approvals are never imported. Code-first light at Gate B repeats green and
  review. Existing confirmed MR/PR watches with a full SHA resume at ci.
  Legacy publication of uncertain outcome requires manual reconciliation.
  If red evidence cannot be reconstructed, finish on legacy or start clean.
- To compare locally, prefix every command with `--shadow`, starting with
  init on a clean linked checkout. Feed events such as
  `--shadow event green --observed '{"passed":true,"next_step":"review"}'`
  plus the usual --flow, --rev and --id. Optional next_step is the legacy result.
  Divergences are recorded in shadow.json. Invalid transitions return an error.
  No build, agent, publication, approval prompt or CI call is executed. Shadow
  state cannot be promoted. Its measurements are grouped separately.
- The guard compares Git-visible files, symlinks, index and HEAD of the
  worktree and main checkout. It cannot observe ignored files, writes outside
  those trees or edits reverted between observations. Submodules and unusual
  Git layouts may require manual handling. Avoid concurrent edits to main.
  File scans cost time proportional to checkout size. This is not a sandbox.
  Separate credentials and host permissions are necessary to prevent direct
  writes by other processes. See [verified host capabilities](hosts.md).
