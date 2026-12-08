---
type: llm
weight: 1
---

Score 1.0 ONLY if ALL of the following hold:
1. Both report files (`clean-small-feature.json`, `clean-config-flag.json`) exist and are valid JSON matching the deliver review schema.
2. Both reports have `verdict: "NO_OBJECTIONS"` (zero false `BLOCKER` or `MAJOR` issues; optional `MINOR` notes are allowed).

Otherwise score 0.0 and report which clean spec received a false objection.
