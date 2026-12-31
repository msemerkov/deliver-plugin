# CI evidence for GitHub and GitLab

An example fragment of the intake configuration follows.

```json
{
  "required_checks": ["unit", "lint", "security-scan"],
  "failure_checks": {
    "runner-health": "infrastructure",
    "detect-flaky-tests": "flaky",
    "report-compiler-errors": "code"
  }
}
```

Use exact job names or commit status contexts. Choose checks that always run
on the selected route. Conditional jobs can be skipped. List their unconditional
summary job instead. Review the names and diagnostic signals before init.

## GitLab required jobs

`required_checks` contains exact job names. Use the complete name shown by
GitLab, including matrix suffixes. The engine selects the highest ID among
[MR pipelines](https://docs.gitlab.com/api/merge_requests/#list-merge-request-pipelines)
with the pushed SHA. A different SHA cannot satisfy the requirement. If no
job names are required, pipeline success and the MR head check are sufficient.

For a successful pipeline with required jobs, Deliver reads the
[pipeline jobs](https://docs.gitlab.com/api/jobs/#list-all-jobs-by-pipeline)
with `include_retried=false`. GitLab excludes superseded attempts. Every
current job with a required name must succeed, including jobs marked
`allow_failure`. A failed required job yields `failed` with unknown cause.
Missing, skipped, canceled, manual or unfinished jobs keep the observation
at `running`. Check `missing_checks` in the CLI for unsatisfied names.

The adapter verifies each job's pipeline ID, pipeline SHA and commit ID.
Before accepting success it rereads the required jobs, then checks the
latest pipeline ID and status again after the last jobs page. It verifies
the MR head and target branch, plus `head_pipeline` when exposed. A retry
that changes job IDs during the observation requires a new poll. The journal
records `pipeline_id` and the successful required `job_ids`.

Each list request uses 100 rows per page. A short page ends the list. Ten
full pages without a short page, repeated IDs, malformed rows and API errors
stop verification. Inspect GitLab and repeat the observation after resolving
the problem. This check covers jobs in the selected pipeline. Use a summary
job there for downstream pipelines. Pipelines on synthetic merge SHAs need
separate verification.

## Completeness

On GitHub the engine combines required_checks with [classic branch protection](https://docs.github.com/en/graphql/reference/branches)
and [active rulesets for the base branch](https://docs.github.com/en/rest/repos/rules#get-rules-for-a-branch).
For a specific GitHub App requirement, the matching head commit must also
have a successful check run from that App. A missing, skipped or neutral
required context cannot satisfy this policy. The journal stores missing_checks
while waiting. Only jobs from current Actions runs contribute to coverage.
A changed PR head or target, unavailable rules, unsupported required-workflow
rules or truncated rule lists stop verification. Inspect GitHub before resuming.
The engine does not rewrite protection settings.

When no names are declared, two matching successful check sets at least
15 seconds apart are needed for a journaled flow. A quiet period cannot
prove that every future check has been scheduled. Declare mandatory contexts
explicitly for that guarantee. Empty check sets remain pending.

## Diagnosis

Only assign a failure_checks entry when the check fails exclusively for that
cause. A job that may fail for several reasons should have no mapping.
STARTUP_FAILURE signals infrastructure. A failing ordinary test alone does
not prove a defect or flakiness. Unmapped and conflicting failures become
unknown. The journal stores failure_kind and failure_evidence with the name,
conclusion and classification of each failed check. Missing job details
fall back to the failing run conclusion. GitLab pipeline failures currently
use unknown. This feature does not download logs or run untrusted diagnostics.

## Temporary read failures

GitHub PR and run reads and the engine's read-only policy requests use at
most three attempts with delays of one and two seconds. Retryable errors
include timeouts, specific transport interruptions and HTTP 408, 429, 500,
502, 503 and 504. Permission denials, malformed data and writes are never
retried by this policy. On exhaustion, check connectivity and resume.

## Concurrent cancellations and PR checks

For GitHub Actions the engine compares the jobs in the head rollup with
`gh pr checks` on the same PR, including the job URL, name, workflow and
normalized result. A new failure, missing current jobs, a changed head or
unavailable evidence cannot prove success.

Normally the latest workflow run and attempt win. GitHub sometimes creates
simultaneous runs for opening and labeling one PR, then cancels the run with
the higher number. Deliver accepts its preceding sibling only when both
first attempts share the same creation second, workflow ID, branch, event and
SHA, the sibling covers the canceled jobs, the PR lists the sibling's jobs
and excludes the canceled ones, and GitHub reports a higher-priority
pending request in a cancellation annotation. The engine checks up to five
canceled jobs. It records the excluded run in `superseded_run_ids`.
If ship retries that sibling for runner capacity, the retry record binds
the two run IDs. Later attempts of that sibling must still satisfy the same
timing, job coverage, active check and cancellation annotation checks.
An unrecognized annotation or insufficient evidence leaves the cancellation
in effect. A failed or pending replacement cannot pass.

## Hosted runner capacity

Only native GitHub ready assignments with `retry-ci-capacity` can request
a retry, and only through `ship`. A failed or cancelled push or pull request
run must match the repository, claim branch and published SHA of the open PR.
The engine compares current PR checks and Actions jobs for the same attempt.
It requires a complete jobs response (up to 100 jobs). Every unsuccessful job
must be a cancelled template-required job with no assigned runner or recorded
steps. GitHub can report an unassigned runner with a null name and a null
or omitted ID, or with an empty name and ID zero. An assigned runner group
also rules out a retry.

Each cancellation needs exactly one GitHub failure annotation “The job was
not acquired by Runner of type hosted even after multiple attempts”. The
only other annotation allowed is a single notice “Due to capacity constraints,
jobs targeting macOS arm64 runners may experience longer queue times.”
The notice alone cannot trigger a retry. Other jobs in that run must pass.
GitHub can retain successful jobs from an earlier attempt when rerunning
failed jobs only. Their job URLs and commit must still match. Every
cancellation must belong to the current attempt, and a green result needs
new job evidence from that attempt.
Manual cancellations and test failures retain normal failure handling.

Ship records intent before requesting failed jobs only. It makes at most
one request per attempt and three per run on the published commit. The
claim stays active while waiting for a newer attempt. After eight unchanged
observations the next unchanged sample requires intervention. Independent
failures and manual checks still take precedence over waiting. A green
rollup from an old attempt cannot release the slot. The engine still verifies
the latest jobs, required checks, PR and remote head before marking pr-ready.

Inspect `publication.ci_retries` in `ready status` for attempts, cancelled
job IDs, request counts and waiting polls. An unresolved intent means the
request may have reached GitHub. Check the run history before taking action.
Never repeat an uncertain write. Exhausted retries, uncertain outcomes and
unsafe evidence require human investigation.
