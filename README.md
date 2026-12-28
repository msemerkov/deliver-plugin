# `deliver` Universal Delivery Skill & Plugin

End-to-end ticket delivery workflow for any git repository: worktree isolation (`.agents/worktrees/`), four routes (`spec`, `prototype-first`, `contract-first`, `light`), spec & parallel code review loops with structured JSON verdicts, session-scoped main-checkout guard, `/deliver resume` via `state.json`, and `statusLine` integration.

Works from a single source of truth across **Claude Code**, **Antigravity**, **Codex**, and **Kimi Code**.

## Deliver 3.0 release candidate

Deliver 3 runs the Rust engine in `enforce` mode for new work. Gate B remains mandatory.
The native package includes the engine, client adapters, reviewer instructions, schemas and
hooks. Installation and normal use require no Python interpreter or Rust toolchain.
Bring Git, your AI client and your project's own build and test tools. Publication also
requires the appropriate forge CLI and credentials.

The signed package is the installation source. The checkout still contains the 2.8
reference implementation for compatibility testing. Loading this checkout directly as
a plugin would bypass the native package.

## Execution Profile by Class

| Class | Writers | Step 4 (Spec Review) | Step 8 (Code Review) |
|---|---|---|---|
| `patch` (`light`) | Orchestrator directly in worktree | Skipped (intake 3–5 line plan) | 1 reviewer (`deliver-correctness-reviewer`, `review_scope: "combined"`) |
| `minor` | `deliver-implementer` + `deliver-tester` | `deliver-engine lint-spec` (0 tokens) + Gate A | 1 reviewer (`deliver-correctness-reviewer`, `review_scope: "combined"`) |
| `major` | `deliver-implementer` + `deliver-tester` | `deliver-engine lint-spec` + `deliver-spec-reviewer` + Gate A | 2 parallel reviewers (`deliver-code-reviewer` + `deliver-correctness-reviewer`) + engine merge |

## Installation

Use a trusted copy of `scripts/install.sh` and the matching `deliver-update`,
`bootstrap.kit` and signed `release.bundle` for macOS or Linux on arm64 or x86_64.
Obtain the two lowercase SHA-256 fingerprints through an independent trusted channel.
The following example assumes those files are in the current directory and that
`UPDATER_SHA256` and `KIT_SHA256` contain the trusted fingerprints.
Choose a new directory under a private parent outside any project. For a first
installation in Codex, run

```sh
tool="$PWD/deliver-update"
store="$HOME/.deliver-native"
/bin/sh scripts/install.sh --target codex --store "$store" \
  --updater "$tool" --updater-sha256 "$UPDATER_SHA256" \
  --kit "$PWD/bootstrap.kit" --kit-sha256 "$KIT_SHA256" \
  --bundle "$PWD/release.bundle"
```

| Target | Registration |
|---|---|
| `codex` | `$CODEX_HOME/skills/deliver` or `~/.codex/skills/deliver`. Add `--chat-approvals` for the optional hook. Review hook trust in Codex after each change. |
| `kimi-code` | `~/.kimi-code/skills/deliver` and the main checkout guard in `~/.kimi-code/config.toml`. Existing custom hook lists require manual review. |
| `antigravity` | `~/.gemini/config/plugins/deliver` with native agents. |
| `claude` | The Claude CLI registers `deliver@deliver-local` from the signed release. |
| `all` | Default. Skips Claude if the CLI is absent. |

Keep user decisions and publication credentials under operator control. In Codex,
select `$deliver` or use `/skills`. In Claude Code use `/deliver`. Use `/deliver resume`
to continue from the linked worktree. Preserve unknown or damaged state for inspection.
A v1 import requires an explicit `migrate` and keeps the original as `state.v1.json`.

### Updates and rollback

Keep the verified updater and trust material. Verify the updater independently before
invoking it directly. For a newer signed bundle use the same store and omit both kit
arguments. Each sequence can be installed once. If registration fails after installation,
inspect the reported client and repeat only `register` with the selected target.

```sh
/bin/sh scripts/install.sh --target codex --store "$store" \
  --updater "$tool" --updater-sha256 "$UPDATER_SHA256" \
  --bundle "$PWD/newer.bundle"
release=$("$tool" verify "$store") || exit 1
"$release/plugin/bin/deliver-engine" doctor
```

Before updating, inspect `status --all` in each repository. Keep active tasks on their
original [pinned profile](updater-rs/README.md#профиль-процесса). Finish unpinned work
before switching a shared client. The installer preserves replaced registrations outside
skill discovery and prints their locations. It does not update every client atomically.
To return the selected client to a previously installed, trusted sequence, use

```sh
"$tool" select "$store" "$PREVIOUS_SEQUENCE" &&
  "$tool" register "$store" codex
```

Restart the affected client. The [updater guide](updater-rs/README.md) covers key rotation,
recovery, task profiles and local package preparation. The [migration record](docs/rust-migration.md)
documents the compatibility checks and limitations.

## Developer verification

The following checks use local test keys and disposable profiles. Python, OpenSSL and Rust
are build and test dependencies. Run from the repository root.

```sh
cargo build --manifest-path engine-rs/Cargo.toml --release --locked
cargo build --manifest-path updater-rs/Cargo.toml --release --locked
/bin/sh tests/install3/check.sh
python3 -IB evals/portability/test_stage3.py
python3 -IB tests/install3/test_registration.py
python3 -IB tests/install3/test_active.py
python3 -IB evals/portability/test_restore123.py
```

The [historical regression suite](tests/engine/) exercises the 2.8 reference implementation.
Run `bash engine-rs/check-release.sh` to compare the Rust release with the frozen reference.
See [role evaluations](evals/README.md) for separate model-backed experiments.
