## Worktree

1. Check ignores for `.agents/worktrees/` and `.agents/deliver/`, use the Git
   common info/exclude when needed. Fetch the named base and create a clean linked
   worktree with `git worktree add .agents/worktrees/<branch-with-slashes-as-plus> -b <branch> origin/<base>`.
   Confirm branch and root. Run every engine command in that root.
2. Save profile.md and the engine config under .agents/deliver/. For light also
   save the confirmed plan.md. Confirm local_checks and paths at intake.
   For .deliver.yaml run profile --config before init (docs/engine.md).
   Operator uses --approve for new or changed commands.
   For new Codex/Claude chat flows with a supported forge, set
   auto_publish=true in config unless the user wants manual publication.
   Set --forge, a reviewed message (first line is the PR/MR title), and labels
   from explicit user instructions and applicable repository rules. Verify the
   labels exist and the forge CLI targets origin. Use [] if none apply. Never
   infer a label that disables a check just to make CI pass.
   When repo rules apply, set auto_labels=true for chat publication unless
   the user specified an exact label set. This adds rule matches to the plan
   before Gate B. Use required_checks for mandatory job names, failure_checks
   only for known diagnostic signals per docs/ci.md. Never ignore missing
   checks or remove a required check to get a successful result.
   For major without a repo spec workflow use the final archive path
   as a spec path so it is reviewed before publication.
3. In .agents/deliver/config.json declare product and test paths (product, tests), specs and contracts as applicable, test argv and agreed build, coverage and named checks. For tests-first confirm expected_failure and either a single-assert Python script or regression (format pytest, junit or jest, relative path, exact id). Require the runner to write a fresh report to DELIVER_TEST_REPORT and preserve its exit status. For targeted JUnit see docs/operations.md#regression-evidence. Include agreed task_budget before init.
4. Adapt this example to the confirmed settings and actual host (claude, codex, antigravity or kimi-code). Stop on error.

```sh
"$D" --compact init --base main --diff-base origin/main --forge github --host codex \
  --route light --class patch --order tests-first --config .agents/deliver/config.json
```
