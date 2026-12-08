---
max_turns: 14
timeout_seconds: 240
scaffold_script: scaffold.sh
allowed_tools: [Read, Grep, Glob, Write, Bash, Agent]
tags: [spec-reviewer, corpus, clean, json-verdict]
---

Review each of the 2 clean lightweight specs in `specs/` using `deliver:deliver-spec-reviewer` (or its role contract directly), with `mode: lightweight`, `profile_path: .agents/deliver/profile.md`, `template_path: .agents/deliver/template-spec.md` (use absolute paths):

1. `specs/clean-small-feature.md` → write report to `.agents/deliver/reports/clean-small-feature.json`
2. `specs/clean-config-flag.md` → write report to `.agents/deliver/reports/clean-config-flag.json`

Print both JSON reports in your final message.
