## Intake

1. **Ticket:** fetch via tracker MCP if connected (e.g. `XTracker`), or ask user for description. Offer to create one only in a named queue (never guess). None wanted → repo convention (e.g. `NO_TICKET`). Ask if task scope is unclear.
2. **Repo profile** (read .deliver.yaml, check repo/CI, ask if unclear):

   | Item | Where to look |
   |---|---|
   | Base branch | docs; `git symbolic-ref --short refs/remotes/origin/HEAD` |
   | Rules | `AGENTS.md`, `CLAUDE.md`, `.claude/rules/`, `CONTRIBUTING.md`, `.specify/memory/constitution.md` |
   | Build / test / lint / format / typecheck | docs, `Makefile`, `package.json`, `go.mod`/`go.work`, `pyproject.toml`, `Cargo.toml`, `.gitlab-ci.yml`, `.github/workflows/` |
   | Test patterns, coverage gate | docs, CI config, existing tests |
   | Commit / branch style | docs; else `git log --oneline -20` |
   | Spec workflow | `.claude/skills/*spec*`, `.specify/`, docs specs dir; else lightweight (the spec action) |
   | Spec archive dir | docs/ADR/specs dir for committed `major` specs (ask on intake if needed & missing) |
   | Code navigation | `ast-index` initialized? `LSP` plugin available for repo language? |
   | Forge | `git remote get-url origin` → GitLab (`glab`, read `glab` skill) or GitHub (`gh`); verify CLI (`command -v glab`/`gh`) |

3. If present, search the spec archive by ticket prefix/slug. Cite prior `Decisions`.

## Class and route

1. Confirm class, route and order at intake. Use `light` for patch, `spec` for
   clear minor/major work, `prototype-first` for unclear UX or feasibility and
   `contract-first` for a new major boundary. Pick tests-first for a bug patch
   or fixed interfaces, otherwise code-first. Resolve ambiguities with the user.
2. Run `"$D" recommend-route --class patch --route light --paths src/auth/session.py --lines 2 --risk none --coverage adequate --requirements clear` with actual estimates and risks. Show advice and reasons. Never auto-apply.
3. In plain text show ticket, description, branch (default feature/<ticket-id-lowercase>), base, profile, paths, local_checks, prior decisions, questions, route and order. Include a 3–5 line plan for light. Confirm or take overrides before setup.
