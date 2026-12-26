"""Build-machine staging for #123. Never edit an existing installation or host profile."""

import argparse
import json
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]


def rewrite(src, text):
    # Only the staged copies change. Keep host tool names (e.g. Claude's Bash).
    text = re.sub(
        r"^- \*\*Plugin scripts:.*$",
        "- Resolve `<plugin_root>` from the directory of SKILL.md (`../..` for plugins, `.` for Codex and Kimi). Set D to its absolute bin/deliver-engine path.",
        text,
        flags=re.M,
    )
    text = re.sub(
        r"(?:<plugin_root>/)?bin/([\w-]+)\.sh\b",
        lambda m: '"$D" ' + ("steps" if m[1] == "route-steps" else m[1]),
        text,
    )
    text = text.replace("parse cleanly with `jq`", "be valid JSON").replace(
        "via Bash", "using the host tools"
    )
    text = text.replace(
        "either a single-assert Python script or regression", "regression"
    ).replace(" or a single-assert Python script", "")
    text = text.replace(" | jq .pointer", "").replace(
        "and give that small JSON object", "and give only the pointer object"
    )
    text = re.sub(r"\[([^]]+)\]\(\.\./(?:tests|lib)/[^)]+\)", r"\1", text)
    if src.name == "SKILL.md" and src.parent.name == "deliver":
        text = text.replace("  Stop here. Never load v2 instructions for legacy.",
            "  In Claude, require admit-claude for every legacy reviewer assignment, including resume. "
            "Stop on missing isolation or refusal. Never load v2 instructions for legacy.")
    if src.parent.name == "agents" and src.name.endswith("-reviewer.md"):
        text = text.replace("Legacy briefs omit these extra fields.",
            "For Claude admission, copy all assigned report_fields unchanged, including job_id, "
            "cycle, reviewer and snapshot_sha256. Use the exported diff and candidate/brief.md "
            "instead of live Git. Ordinary legacy briefs omit these fields.")
        text = text.replace("## Return value", """## Return value

For a Claude admission job with job_id and snapshot_sha256, override all other return
instructions. Write the assigned JSON and reply with this exact unquoted line only.

```
report_path: .agents/deliver/reports/assigned.json
```

For all other assignments follow the rules below.""")
    if src.name == "legacy-workflow.md":
        text = text.replace("$DELIVER_SESSION_ID", "${KIMI_CODE_SESSION_ID:-$DELIVER_SESSION_ID}")
        text = text.replace("Claude Code's `PreToolUse` guard", "the Claude Code and Kimi Code `PreToolUse` guards")
        text = text.replace("## Resume", "For Kimi Code, stop if KIMI_CODE_SESSION_ID is empty. Use the current session on every progress write.\n\n## Resume", 1)
        start = text.index("Validate reports via")
        end = text.index("Run reviewers", start)
        text = text[:start] + (
            'In Claude follow the mandatory admission procedure above. Other hosts must use `"$D" validate-review-json <report_path>` and route by verdict and issue owner. '
        ) + text[end:]
        text = text.replace("## Resume", """## Mandatory Claude admission (Steps 4 and 8, including resume)

This procedure overrides direct dispatch, parallelism and report paths for Claude reviews.
Use a trusted macOS or Linux installation. Linux requires a dedicated, unprivileged,
loopback-only environment with Landlock ABI 6 or newer and seccomp. Stop if unavailable.
Use an absolute Claude CLI, dedicated loopback Messages relay port
and trusted absolute consumer outside the export. Never take these from repository settings.
Prepare a fresh private JOB path and a separate read-only EXPORT of the exact review inputs
with brief.md, scope, profile, spec, diff and relevant files. Include prior snapshots for retries.
Use this command for each required review cycle (1 through 3).

```
"$D" admit-claude JOB EXPORT CYCLE STAGE /absolute/claude PORT -- /absolute/consumer [args...]
```

Choose `spec` for Step 4 major, `combined` for Step 8 light/minor, `major` for Step 8 major
(both reviewers in separate sequential sessions). The consumer reads the verified bundle
from stdin (base64 files, snapshot_sha256, reports keyed by role). Use only those bytes.
Continue to the human gate only on exit 0 and accepted=true for this exact snapshot.
On objections inspect the assigned report for fixes and repeat with a fresh job.
On missing prerequisites, changed inputs or any other failure stop. No direct Agent,
standalone validator, parent success or hook result can substitute for admission.

## Resume""", 1)
    if src.name == "engine.md":
        text = (
            text[: text.index("Run on macOS")]
            + "Run on macOS or Linux with Git. "
            + text[text.index("Use a trusted plugin") :]
        )
        text = (
            text[: text.index("The engine validates")]
            + (
                'Use `"$D" validate-review-json <report>` and `"$D" merge-review-reports <output> <inputs...>`. '
                "The engine verifies the reviewer, flow, revision and hashes. Invalid reports block review.\n\n"
            )
            + text[text.index("## Route advice") :]
        )
        text = (
            text[: text.index(" Example\n.agents/deliver/config.json")]
            + (
                " For tests-first declare a [regression target and report](operations.md#regression-evidence).\n\n"
            )
            + text[text.index("Use actual agreed commands") :]
        )
        text = (
            text[: text.index(" The example\nuses a single Python")]
            + text[text.index("\n\nProduct and test scopes") :]
        )
    if src.name == "operations.md":
        text = (
            text[: text.index("Without a suite report")]
            + "A tests-first profile without a suite report is rejected before initialization.\n\n"
            + text[text.index("The engine binds RED") :]
        )
    if src.name == "hosts.md":
        text = (
            "# Native hosts\n\n## Worktree write isolation\n\nCheck both worktrees after every dispatch. The write guard covers Claude editing tools and Kimi Write/Edit in registered profiles.\n\n## Chat decisions\n\nUse the staged Codex profile only after checking the absolute command. "
            + text[text.index("Use the Codex CLI") : text.index("## Repeatable checks")]
        )
    if src.name == "publication.md":
        text = text.split("## Reproduce the offline tests")[0]
    if re.search(r"\.sh\b|\bjq\b|single-assert Python|via Bash", text):
        raise ValueError(f"legacy command in {src}")
    return text


def stage(binary, dest, prefix=None):
    dest = dest.absolute()
    prefix = dest.resolve() if prefix is None else prefix
    if (
        not prefix.is_absolute()
        or ".." in prefix.parts
        or any(ord(c) < 32 for c in str(prefix))
    ):
        raise ValueError("invalid package path")
    dest.mkdir(mode=0o700)
    try:
        # Absolute hook registrations bind this disposable tree to its final location.
        package = dest.resolve() / "plugin"
        engine = package / "bin/deliver-engine"
        engine.parent.mkdir(parents=True)
        shutil.copy2(binary, engine)
        with tempfile.TemporaryDirectory() as home:
            report = subprocess.check_output(
                [engine, "doctor"], env=dict(PATH=home, HOME=home), cwd=home, timeout=15
            )
            if json.loads(report).get("runtime") != "rust":
                raise ValueError("native build required, omit legacy-compat")
        command = shlex.quote(str(prefix / "plugin/bin/deliver-engine"))
        for folder in ("skills", "agents", "docs"):
            source = ROOT / folder
            files = (
                source.rglob("*.md")
                if folder != "docs"
                else (
                    source / (name + ".md")
                    for name in (
                        "ci",
                        "context",
                        "engine",
                        "engine-routes",
                        "legacy-workflow",
                        "operations",
                        "publication",
                        "hosts",
                    )
                )
            )
            for src in files:
                out = package / src.relative_to(ROOT)
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(rewrite(src, src.read_text()))
        (package / "docs/diagnostics.md").write_text(
            '# Diagnostics\n\nRun `"$D" doctor`. Check local_tools, client_ready and publication_ready separately. Verify hook trust in the client before using chat decisions.\n'
        )
        (package / "docs/reliability.md").write_text(
            '# Local metrics\n\nRun `"$D" metrics` to read the shared Git metrics directory. See `"$D" metrics --help` for filters.\n'
        )
        shutil.copytree(ROOT / "schemas", package / "schemas")
        shutil.copytree(
            ROOT / ".claude-plugin",
            package / ".claude-plugin",
            ignore=shutil.ignore_patterns("marketplace.json"),
        )

        def manifest(path, events):
            path.parent.mkdir(parents=True, exist_ok=True)
            hooks = {}
            for event, args, timeout in events:
                group = dict(
                    hooks=[
                        dict(
                            type="command",
                            command=command + " " + args,
                            timeout=timeout,
                        )
                    ]
                )
                if event == "PreToolUse":
                    group["matcher"] = "Edit|Write|NotebookEdit"
                hooks[event] = [group]
            path.write_text(json.dumps(dict(hooks=hooks), indent=2) + "\n")

        manifest(
            package / "hooks/hooks.json",
            [
                ("SessionStart", "session-env", 5),
                ("PreToolUse", "guard-main-checkout", 10),
                ("SubagentStop", "subagent-stop", 10),
                ("UserPromptSubmit", "chat-gate claude", 20),
            ],
        )
        manifest(
            dest / "codex/hooks.json", [("UserPromptSubmit", "chat-gate codex", 20)]
        )
        (dest / "statusline.json").write_text(
            json.dumps(
                dict(statusLine=dict(type="command", command=command + " statusline"))
            )
            + "\n"
        )
        for host in ("codex", "kimi"):
            skill = dest / host / "skills/deliver"
            shutil.copytree(package / "skills/deliver", skill)
            for name in ("bin", "docs", "schemas", "agents"):
                (skill / name).symlink_to("../../../plugin/" + name)
        (dest / "kimi/guard.json").write_text(json.dumps(
            command + " guard-main-checkout kimi || exit 2") + "\n")
        ag = dest / "antigravity"
        ag.mkdir()
        shutil.copy2(ROOT / "adapters/antigravity/plugin.json", ag)
        for name in ("skills", "bin", "docs", "schemas"):
            (ag / name).symlink_to("../plugin/" + name)
        subprocess.run(
            [
                "bash",
                ROOT / "scripts/render-antigravity-agents.sh",
                package / "agents",
                ag / "agents",
            ],
            check=True,
        )
        return engine
    except BaseException:
        shutil.rmtree(dest)
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("dest", type=Path)
    parser.add_argument(
        "--prefix", type=Path, help="absolute final directory on the target machine"
    )
    args = parser.parse_args()
    print(stage(args.binary, args.dest, args.prefix))
