## Independent review

Use reviewers and report paths in next. The engine runs the spec linter itself. For major also dispatch the spec reviewer at spec_review. At review use combined correctness for patch/minor, correctness-only plus code review for major. Inspect new untracked files too.
Each reviewer writes only its own JSON, with exact reviewer name and report_fields copied verbatim into the root. Inspect each report and the merged result. Include findings and deviations in summaries.

- Max 3 cycles. Validate reports via `SubagentStop` or `<plugin_root>/bin/validate-review-json.sh <report_path>`; route/exit strictly by JSON (`verdict`, `issues[].owner`). Run reviewers in a single pass on the active strong model (override only if user asks).
- **Delta review (cycle ≥ 2):** before fixing `OBJECTIONS`, save snapshot (`spec-snapshot-<c>.md` or `diff-snapshot-<c>.patch`) and pass `prior_report_path` + `prior_snapshot_path`.
- **Cycle limit:** after 3 cycles without `NO_OBJECTIONS`, notify (`cycle-limit`) and ask user how to proceed.
