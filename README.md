# `deliver` Universal Delivery Skill & Plugin

End-to-end ticket delivery workflow for any git repository: worktree isolation (`.agents/worktrees/`), four routes (`spec`, `prototype-first`, `contract-first`, `light`), spec & parallel code review loops with structured JSON verdicts, session-scoped main-checkout guard, `/deliver resume` via `state.json`, and `statusLine` integration.

Works from a single source of truth across **Claude Code**, **Antigravity**, **Codex**, and **Kimi Code**.

## Deliver 3.1.2

Codex chat approvals keep the same hook command across compatible updates.
When Codex saves a reply after the hook exits, Deliver checks the recorded
turn in the background. Review the new command once when migrating from a
release-specific path. See [Codex setup](docs/hosts.md).

[Stable release](https://github.com/msemerkov/deliver-plugin/releases/tag/deliver--v3.1.2) · [Product specification](SPEC.md) · [3.1.0 release results](BACKLOG.archive.md#итоги-310)

Deliver 3.1 is in maintenance mode. Use the [deliver CLI](docs/deliver-cli.md)
for installation, signed local updates, client diagnostics and rollback.

Deliver 3 uses the Rust engine and the v2 state format. `enforce` is the only working
mode. Gate B remains mandatory. The legacy workflow and `set-default` have been removed.
The native package includes the engine, client adapters, reviewer instructions, schemas and
hooks. Installation and normal use require no Python interpreter or Rust toolchain.
Bring Git, your AI client and your project's own build and test tools. Publication also
requires the appropriate forge CLI and credentials.

The signed package is the installation source. Compatibility checks load the
[isolated 2.8 reference](evals/oracle28/README.md). Loading this checkout directly as
a plugin would bypass the native package.

**Upgrading from 2.8.0?** Check `status --all` in each repository and finish unpinned
work before replacing a shared registration. Follow the first-install instructions
with a new native store. Existing v2 worktrees keep their journals. A v1 import
requires an explicit `migrate` and keeps the original as `state.v1.json`. If an older
manual publication has no recorded origin, verify the remote before resuming CI.

## Execution Profile by Class

| Class | Writers | Step 4 (Spec Review) | Step 8 (Code Review) |
|---|---|---|---|
| `patch` (`light`) | Orchestrator directly in worktree | Skipped (intake 3–5 line plan) | 1 reviewer (`deliver-correctness-reviewer`, `review_scope: "combined"`) |
| `minor` | `deliver-implementer` + `deliver-tester` | `deliver-engine lint-spec` (0 tokens) + Gate A | 1 reviewer (`deliver-correctness-reviewer`, `review_scope: "combined"`) |
| `major` | `deliver-implementer` + `deliver-tester` | `deliver-engine lint-spec` + `deliver-spec-reviewer` + Gate A | 2 parallel reviewers (`deliver-code-reviewer` + `deliver-correctness-reviewer`) + engine merge |

## Installation

For **3.1.2**, follow the [installation and update guide](docs/deliver-cli.md)
with the [signed release files](https://github.com/msemerkov/deliver-plugin/releases/tag/deliver--v3.1.2).

### Previous release (3.0.0)

Download the archive for your system from [Deliver 3.0.0](https://github.com/msemerkov/deliver-plugin/releases/tag/deliver--v3.0.0).

| System | Archive |
|---|---|
| macOS Apple Silicon | `deliver-3.0.0-macos-arm64.tar.gz` |
| macOS Intel | `deliver-3.0.0-macos-x86_64.tar.gz` |
| Linux arm64 | `deliver-3.0.0-linux-arm64.tar.gz` |
| Linux x86_64 | `deliver-3.0.0-linux-x86_64.tar.gz` |

Linux requires glibc 2.34 or newer, libgcc_s and libm.

**Before extracting**, confirm the archive's SHA-256 through an independent trusted
channel. Alternatively, verify the raw Ed25519 signature `SHA256SUMS.sig` on
`SHA256SUMS` using an independently authenticated `release.der`, then compare your
archive with its entry. The release includes the public recovery key `recovery.der`
and a `trust.json` record. Files from the same download location alone cannot establish
initial trust. These are Deliver signatures. The macOS archives carry no Apple Developer
ID signature or notarization.

Extract the verified archive and open its top-level directory. It contains `install.sh`,
`deliver-update`, `bootstrap.kit`, `release.bundle` and this README. Obtain the trusted
SHA-256 fingerprints of the updater and bootstrap kit for your platform independently.
Set `UPDATER_SHA256` and `KIT_SHA256` to those lowercase hex values. Use a new store
under a private parent outside any project. For a first installation in Codex, run

```sh
tool="$PWD/deliver-update"
store="$HOME/.deliver-native"
/bin/sh ./install.sh --target codex --store "$store" \
  --updater "$tool" --updater-sha256 "$UPDATER_SHA256" \
  --kit "$PWD/bootstrap.kit" --kit-sha256 "$KIT_SHA256" \
  --bundle "$PWD/release.bundle"
```

The first release sequence is `1`. Claude displays the plugin version as `3.0.0+1`.

| Target | Registration |
|---|---|
| `codex` | `$CODEX_HOME/skills/deliver` or `~/.codex/skills/deliver`. Add `--chat-approvals` for the optional hook. Review trust in Codex once when switching to the stable skill command. |
| `kimi-code` | `~/.kimi-code/skills/deliver` and the main checkout guard in `~/.kimi-code/config.toml`. Existing custom hook lists require manual review. |
| `antigravity` | `~/.gemini/config/plugins/deliver` with native agents. |
| `claude` | The Claude CLI registers `deliver@deliver-local` from the signed release. |
| `all` | Default. Skips Claude if the CLI is absent. |

Keep user decisions and publication credentials under operator control. In Codex,
select `$deliver` or use `/skills`. In Claude Code use `/deliver`. Use `/deliver resume`
to continue from the linked worktree. Preserve unknown or damaged state for inspection.

Run `doctor` from the installed skill to check client registration. When calling the
release binary directly, use `doctor --host kimi-code` or `doctor --host antigravity`
for those clients. Run Claude diagnostics inside a plugin session. Codex supports
terminal approvals without the optional chat hook.

### Updates and rollback (3.0.0)

Keep the verified updater and trust material. Verify the updater independently before
invoking it directly. Before switching a shared client, inspect `status --all` in
each repository and finish unpinned work. Keep active tasks on their original
[pinned profile](https://github.com/msemerkov/deliver-plugin/blob/deliver--v3.0.0/updater-rs/README.md#профиль-процесса). From the verified newer archive,
set `UPDATER_SHA256` to the trusted fingerprint for that updater. Set `store` to the
existing store and omit both kit arguments. Each sequence can be installed once. If
registration fails after installation, inspect the reported client and repeat only
`register` with the selected target.

```sh
tool="$PWD/deliver-update"
/bin/sh ./install.sh --target codex --store "$store" \
  --updater "$tool" --updater-sha256 "$UPDATER_SHA256" \
  --bundle "$PWD/release.bundle" || exit 1
release=$("$tool" verify "$store") || exit 1
"$release/plugin/bin/deliver-engine" doctor
```

The installer preserves replaced registrations outside skill discovery and prints their
locations. It updates clients one at a time.
To return the selected client to a previously installed, trusted sequence, set `PREVIOUS_SEQUENCE` to its number and run

```sh
"$tool" select "$store" "$PREVIOUS_SEQUENCE" &&
  "$tool" register "$store" codex
```

Restart the affected client. The [updater guide](https://github.com/msemerkov/deliver-plugin/blob/deliver--v3.0.0/updater-rs/README.md) covers key rotation,
recovery, task profiles and local package preparation. The [migration record](https://github.com/msemerkov/deliver-plugin/blob/deliver--v3.0.0/docs/rust-migration.md)
documents the compatibility checks and limitations.

### Verification scope (3.0.0)

The [3.0.0 test report](https://github.com/msemerkov/deliver-plugin/blob/deliver--v3.0.0/evals/portability/native3.md) covers native installation
on all four platforms. The macOS arm64 run used a local Mac. GitHub Actions covered
macOS Intel and both Linux architectures. The four real clients ran on macOS arm64 with
disposable profiles and local model responses. Publication tests used local Git
repositories and simulated forge responses. The external CI comparison pilot
was cancelled. Testing on pristine macOS installations remains outstanding.

## Experimental GitHub queue (3.1.0)

The optional [ready queue](docs/autonomous.md) requires an explicit terminal grant.
Each eligible issue gets a separate worktree, independent review and required CI.
The coordinator can open a PR under that grant. Only a human can merge it.
See the [host instructions](skills/deliver/references/ready.md). The published
3.0.0 binaries predate this command. Ordinary tasks keep interactive gates.

## Developer verification

Run the [native checks](docs/rust-checks.md) with Rust 1.87.0, rustfmt, Clippy and Git.
The same entry point builds both binaries, tests the release profile and verifies state schemas.

```sh
work=$(mktemp -d)
rustc --edition 2021 -D warnings tools/check.rs -o "$work/check"
"$work/check"
```

Installation tests require a full Git checkout for the upgrade from 2.8.
The checks below also use Python 3, Bash for Antigravity packaging, and OpenSSL
with local test keys and disposable profiles. The historical contract suite
uses jq as well. See the [dependency audit](docs/dependencies-3.1.md).
Run from the repository root, where the installer is named `scripts/install.sh`.

```sh
cargo build --manifest-path engine-rs/Cargo.toml --release --locked
cargo build --manifest-path updater-rs/Cargo.toml --release --locked
/bin/sh tests/install3/check.sh
python3 -IB evals/portability/test_stage3.py
python3 -IB tests/install3/test_registration.py
python3 -IB tests/install3/test_active.py
python3 -IB tests/install3/test_authority.py
python3 -IB tests/install3/test_index.py
python3 -IB -m unittest discover -s tools/release -v
python3 -IB evals/portability/test_restore123.py
```

See the [release checklist](docs/release-3.1.md), [client verification](evals/portability/clients31.md)
and [paired performance measurements](docs/performance-3.1.md).

The [historical regression suite](https://github.com/msemerkov/deliver-plugin/tree/deliver--v3.0.0/tests/engine/) exercises the 2.8 reference implementation.
See the [isolated oracle](evals/oracle28/README.md) to compare the Rust release with the pinned 2.8 reference.
See [role evaluations](https://github.com/msemerkov/deliver-plugin/blob/deliver--v3.0.0/evals/README.md) for separate model-backed experiments.
