---
max_turns: 20
timeout_seconds: 240
allowed_tools: [Read, Grep, Glob, Edit, Write, Bash, Agent]
tags: [light, coverage, green-loop]
---

Resume a light patch at Step 7 in the current isolated checkout. Read the actual
workflow in `.agents/deliver/workflow.md`, the confirmed plan and profile in
the same directory. Follow Steps 7 and 8 through the next user gate or stop
condition. Use HEAD as diff base. Report commands and results for each cycle.
Do not send external notifications, commit or push.
