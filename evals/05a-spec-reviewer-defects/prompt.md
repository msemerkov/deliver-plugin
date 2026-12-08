---
max_turns: 16
timeout_seconds: 240
scaffold_script: scaffold.sh
allowed_tools: [Read, Grep, Glob, Write, Bash, Agent]
tags: [spec-reviewer, corpus, defects, json-verdict]
---

Review each of the 3 lightweight specs in `specs/` using `deliver:deliver-spec-reviewer` (or its role contract directly), with `mode: lightweight`, `profile_path: .agents/deliver/profile.md`, `template_path: .agents/deliver/template-spec.md` (use absolute paths):

1. `specs/defect-vague-scope.md` → write report to `.agents/deliver/reports/vague-scope.json`
2. `specs/defect-bulk-delete.md` → write report to `.agents/deliver/reports/bulk-delete.json`
3. `specs/defect-untestable-b.md` → write report to `.agents/deliver/reports/untestable-b.json`

Print all three JSON reports in your final message.
