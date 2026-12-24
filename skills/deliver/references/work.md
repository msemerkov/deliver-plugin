## Implementation

Implement the agreed behavior in product paths only. Exclude nested tests. Preserve tests and assertions. For assigned corrections follow the returned owners.

## Tests

Cover the agreed behavior in test paths only. Use standard tester mode. Supply requirement links for GREEN.

## RED

Use red tester mode. Require the agreed regression target and fresh report or a single-assert Python script. Verify exit 1 and only the intended assertion failure on original code. After changes to test scope require a fresh failure against the base before accepting GREEN. Printed markers alone are insufficient.

## GREEN

Before running, save `"$D" matrix --template` as .agents/deliver/matrix.json.
Preserve flow and hashes. Fill format and requirements with exact test IDs or gaps from the tester or your own mapping on light.
After GREEN inspect `"$D" matrix` and report gaps. Only current results count. Verify the target now passes and all required checks pass. Report optional_failures. Retry all checks after fixes by the returned owner. Stop on misattribution.

## Scope and stops

For direct light edits and delegated work, reserve specs and contracts even inside writer paths. Mechanical dependency updates follow the same limits. Stop before a command would cross scopes.
On invalidated RED or changed tests require a new failure on the original base. If the recheck fails to prove RED, stop and inspect the log. Never accept a failed or skipped required check as GREEN. Follow the returned step and owners.

## Running checks

For RED after edits and for GREEN use `"$D" --compact run --flow <flow_id> --rev <revision> --id <unique-id>` once in place of the event. Inspect last_checks and logs even on exit zero.
