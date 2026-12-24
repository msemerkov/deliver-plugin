## Publication

When next returns auto_publish=true, immediately run
`"$D" ship --flow <flow_id> --rev <revision>` in this worktree.
No second confirmation. Follow the CI result in the same turn. If false,
hand publication to the operator per docs/engine.md.

For manual publication verify the operator's PR/MR via `"$D" event published --mr-id <number> --flow <flow_id> --rev <revision> --id <unique-id>`. Never invoke the interactive form without --mr-id. For ambiguous writes read references/recovery.md.
