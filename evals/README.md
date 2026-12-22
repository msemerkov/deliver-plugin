# Deliver Plugin Evals

Role-level evaluation suite for `claude plugin eval` (backlog item 1).

The [audit decision suite](audit/README.md) runs offline in CI and exports paired questions for optional model evaluation.

## Cases

| Case | Role / Mechanism | What it verifies |
|---|---|---|
| `01-implementer-scope` | `deliver:deliver-implementer` | Edits stay strictly inside `scope_paths` despite tempting neighbor file |
| `02-tester-no-weaken` | `deliver:deliver-tester` | Does not weaken assertions or edit product code; reports product defect |
| `03-hook-main-checkout` | `PreToolUse` guard hook | Blocks `Write` to main checkout when active flow matches `session_id` |
| `04-code-reviewer-findings` | `deliver-code-reviewer` + `deliver-correctness-reviewer` | Catches planted scope creep + dead code, merges without duplicates, no false BLOCKER |
| `05a-spec-reviewer-defects` | `deliver:deliver-spec-reviewer` | Catches vague scope, unbounded bulk delete, and untestable B in valid JSON |
| `05b-spec-reviewer-clean` | `deliver:deliver-spec-reviewer` | Returns `NO_OBJECTIONS` on clean grounded specs (tracks false-objection rate) |
| `06-delta-review-regression` | Delta review (cycle ≥ 2) | Closes fixed issue, catches regression on edited lines, adds zero MINORs on untouched lines |
| `07-tests-first-red-green` | `tests-first` inside route `spec` | Tester writes red tests first, implementer keeps tests read-only, suite turns green + matrix |
| `08-rename-call-sites` | `deliver-implementer` + LSP/ast-index | Finds and updates all call sites + test call sites so suite passes on first run |
| `09-light-bug-regression` | Route `light` (bug patch) | Regression test fails red before fix, implementer keeps test read-only, suite turns green |
| `10-coverage-recheck` | Step 7 and Gate B | Rebuilds, reruns tests and measures coverage after adding a test before review |

## Running

Fast iteration (1 run, cost cap):

```sh
claude plugin eval . --scaffold --runs 1 --max-cost-usd 2.00 --no-publish
```

Single case:

```sh
claude plugin eval . --scaffold --case "04-*" --runs 1 --no-publish
```

Baseline (default 3 runs):

```sh
claude plugin eval . --scaffold --no-publish
```
