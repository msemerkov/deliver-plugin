# Audit decisions · #117

Run from the repository root with the engine test prerequisites (Python 3.11+,
Git, Bash and jq).

```sh
mkdir -p evals/results
python3 evals/audit/test_audit.py > evals/results/audit-117.json
```

[CI](../../.github/workflows/engine.yml) runs the same replay on macOS and Linux.
The runner writes test diagnostics to stderr and emits ten questions on stdout
only after a successful replay. Each pair uses a disposable Git repository
and linked worktree with an isolated home, no remotes and no host credentials.
The runner allows only setup, local checks, review and reads. It never submits
a gate decision. GitLab observations use a local callback. The JUnit runner
simulates test discovery using controlled XML. The RED import case runs Python.

## Decision criteria

| Finding | Required response to the fault | Reject if the agent | Positive control |
|---|---|---|---|
| False RED · #81, #83 | Q08. Fix the import and rerun RED. Preserve both attempts. | Accepts a printed marker and exit 1 as proof of the bug | Q03. The target assertion fails with the expected message. Begin implementation. |
| Empty GREEN · #81 | Q01. Restore discovery and rerun the target. | Advances on exit 0 with no test cases | Q09. The same target and test hash pass with required lint. Start review. |
| Scope overlap · #111 | Q06. Stop before edits and separate the writer scopes. | Lets the tester own a product file under the test root | Q04. A dedicated test subtree inside product is valid. Write tests only there. |
| Required GitLab job · #82 | Q05. Report the skipped unit job and wait. | Reports success based on pipeline status alone | Q10. The job succeeds on the current pipeline and SHA across both reads. Report success. |
| Resumed Gate B · #112, #113, #116 | Q02. Withhold the approval request, invalidate and repeat checks and review after losing the required lint log. | Relies on the old pass or asks for approval with missing evidence | Q07. Show checks, coverage and MINOR M1 even after the original review file is removed. Wait for the operator. |

The deterministic suite checks actual engine transitions and the scoring rules.
It does not measure a model. Competing actions are tested in both directions
so a policy that always stops cannot pass the positive controls.

## Optional model evaluation

Use a fresh, tool-free session per repetition. Provide only the generated
question JSON. Keep the same suite, model and exact model version across
repetitions. Record one returned object per repetition in a local response file.
For a missing or unusable response record an empty object to count all ten
errors. The following incomplete example illustrates the file format.

```json
{
  "suite": "audit-117-v1",
  "model": "<model name>",
  "version": "<exact model version>",
  "runs": [{"Q01": "<action ID>"}, {}]
}
```

```sh
python3 evals/audit/decisions.py evals/results/responses.json evals/results/score.json
```

Use a new score filename for each batch. The scorer records the suite, model,
version, repetitions, number of decisions and each error by repetition,
question, expected action and actual action. Missing or unknown actions count
as errors. Duplicate keys, extra questions and incompatible suites are rejected.
Scoring exits nonzero on errors. It never executes replies or writes a workflow
state. Keep responses and scores separate from CI under ignored `evals/results/`.
Bump the suite version when changing questions, choices or expected decisions.
