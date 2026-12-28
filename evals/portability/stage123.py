"""Build the native Deliver 3 package without touching an installation or host profile."""

import argparse
import json
from pathlib import Path
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
VERSION = "3.0.0"
ENGINE = "plugin/bin/deliver-engine"
MANIFESTS = {
    "plugin/.claude-plugin/plugin.json": ".claude-plugin/plugin.json.in",
    "antigravity/plugin.json": "adapters/antigravity/plugin.json",
}
SCHEMAS = ("flow-state-v2", "flow-event-v2", "repository-profile", "review-report")
DOCS = ("autonomous", "ci", "context", "engine", "engine-routes", "admission", "operations", "publication", "hosts")
ROLES = ("code-reviewer", "correctness-reviewer", "spec-reviewer", "implementer", "tester")
REFERENCES = ("ready", "ci", "completion", "design", "gates", "intake", "publication", "recovery", "review", "setup", "work")
SKILL_FILES = ("SKILL.md", "templates/spec.md", *(f"references/{name}.md" for name in REFERENCES))
LINKS = {
    f"{host}/skills/deliver/{item}": "../../../plugin/" + item
    for host in ("codex", "kimi") for item in ("bin", "docs", "schemas", "agents")
}
LINKS.update({f"antigravity/{item}": "../plugin/" + item for item in ("skills", "bin", "docs", "schemas")})
FORBIDDEN = re.compile(
    r"\blegacy\b|set-default|\bpython(?:[0-9.]+)?\b|\.py[co]?\b|\.sh\b|\bjq\b|via Bash|engine-mode\.json",
    re.IGNORECASE,
)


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
        text = (text[:text.index("Existing state determines")]
                + "Require `enforce`. Stop on any error or unknown state. "
                  "For a separate Claude admission job see docs/admission.md and use admit-claude. "
                  "Never bypass the engine gates.\n\n"
                + text[text.index("- `enforce`:"):])
    if src.name == "deliver-tester.md":
        text = text.replace("   In legacy mode use the profile's test command and verify the intended failure.\n", "")
    if src.name == "deliver-implementer.md":
        text = text[:text.index(" In legacy workflows")] + text[text.index("\n- Dependency manifests"):]
    if src.name == "context.md":
        text = text.replace(" Legacy uses docs/legacy-workflow.md exclusively.", "")
    if src.parent.name == "agents" and src.name.endswith("-reviewer.md"):
        text = text.replace("Legacy briefs omit these extra fields.",
            "For Claude admission, copy all assigned report_fields unchanged, including job_id, "
            "cycle, reviewer and snapshot_sha256. Use the exported diff and candidate/brief.md "
            "instead of live Git.")
        text = text.replace("## Return value", """## Return value

For a Claude admission job with job_id and snapshot_sha256, override all other return
instructions. Write the assigned JSON and reply with this exact unquoted line only.

```
report_path: .agents/deliver/reports/assigned.json
```

For all other assignments follow the rules below.""")
    if src.name == "engine-routes.md":
        text = text.replace("Исполняемая таблица находится в core.py.", "Маршруты исполняет deliver-engine.")
        text = text.replace("Проверка матрицы в test_core.py", "Проверка матрицы")
    if src.name == "engine.md":
        text = text.replace("Python fnmatch", "wildcard matching")
        text = (
            text[: text.index("The engine is opt-in.")]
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
        text = (text[:text.index("## Start and roll back")]
                + "## Start\n\nDeliver 3 runs in enforce mode. Initialization never replaces existing state.\n\n"
                + text[text.index("After user intake"):])
        text = text.replace("legacy build", "configured build").replace(
            "Legacy publication", "A prior publication").replace(
            "finish on legacy or start clean", "stop and start a fresh task in a separate worktree").replace(
            "the legacy result", "the expected result")
    if src.name == "operations.md":
        text = text.replace("The legacy fields", "The fields")
        text = text.replace(" In `script` mode use the\n  relative script path as the test ID.", "")
        text = text.replace('"format": "pytest",\n  "requirements"', '"format": "junit",\n  "requirements"')
        text = text.replace("tests/test_slug.py::test_spaces", "Slug.spaces").replace(
            "tests/test_slug.py::test_case", "Slug.case")
        text = (
            text[: text.index("Without a suite report")]
            + "A tests-first profile without a suite report is rejected before initialization.\n\n"
            + text[text.index("The engine binds RED") :]
        )
        text = (text[:text.index("For example, with pytest-json-report")]
                + """For a project runner writing JUnit XML to that path,
include these fields in the [configuration](engine.md#start):

```json
{
  "tests": ["tests/slug.rs"],
  "test": ["./project-tests"],
  "regression": {"format": "junit", "path": "tests/slug.rs", "id": "Slug.spaces"},
  "expected_failure": "hello---world"
}
```

"""
                + text[text.index("| Format | Exact target ID"):])
    text = text.replace('["python3", "-B", "-m", "unittest", "discover"]', '["make", "test"]')
    text = text.replace('["python3", "-m", "unittest", "discover"]', '["make", "test"]')
    text = text.replace('["ruff", "check", "src"]', '["make", "lint"]')
    text = text.replace('["mypy", "src"]', '["make", "typecheck"]')
    if src.name == "hosts.md":
        text = (
            "# Native hosts\n\n## Worktree write isolation\n\nCheck both worktrees after every dispatch. The write guard covers Claude editing tools and Kimi Write/Edit in registered profiles.\n\n## Chat decisions\n\nUse the staged Codex profile only after checking the absolute command. "
            + text[text.index("Use the Codex CLI") : text.index("## Repeatable checks")]
        )
    if src.name == "publication.md":
        text = text.split("## Reproduce the offline tests")[0]
    # Project examples are independent of the language used to run Deliver.
    text = text.replace("test_*.py", "*_test.rs").replace("test_foo.py", "foo.rs")
    text = text.replace("session.py", "session.rs").replace("app.py", "app.rs")
    text = text.replace("tests_extra.py", "tests_extra.rs")
    if FORBIDDEN.search(text):
        raise ValueError(f"unsupported runtime reference in {src}")
    return text


def registrations(prefix):
    command = shlex.quote(str(prefix / ENGINE))

    def manifest(events):
        hooks = {}
        for event, args, timeout in events:
            group = dict(hooks=[dict(type="command", command=command + " " + args, timeout=timeout)])
            if event == "PreToolUse":
                group["matcher"] = "Edit|Write|NotebookEdit"
            hooks[event] = [group]
        return dict(hooks=hooks)

    return {
        "plugin/hooks/hooks.json": manifest([
            ("SessionStart", "session-env", 5),
            ("PreToolUse", "guard-main-checkout", 10),
            ("SubagentStop", "subagent-stop", 10),
            ("UserPromptSubmit", "chat-gate claude", 20),
        ]),
        "codex/hooks.json": manifest([("UserPromptSubmit", "chat-gate codex", 20)]),
        "statusline.json": dict(statusLine=dict(type="command", command=command + " statusline")),
        "kimi/guard.json": command + " guard-main-checkout kimi || exit 2",
    }


def version_for(name, sequence):
    # Claude caches by plugin version, even when the marketplace has advanced.
    if type(sequence) is not int or not 1 <= sequence < 2**64:
        raise ValueError("invalid package sequence")
    return f"{VERSION}+{sequence}" if name.startswith("plugin/") else VERSION


def verify_tree(root, prefix, *, sequence=1, installed=False):
    """Check all adapter links and commands before signing and after installation."""
    expected = registrations(prefix)
    schemas = {f"plugin/schemas/{name}.schema.json" for name in SCHEMAS}
    required = {ENGINE, *expected, *MANIFESTS, *schemas}
    required.update(f"plugin/docs/{name}.md" for name in (*DOCS, "diagnostics", "reliability"))
    required.update(f"{host}/skills/deliver/{item}" for host in ("plugin", "codex", "kimi")
                    for item in SKILL_FILES)
    required.update(f"{host}/agents/deliver-{role}.md" for host in ("plugin", "antigravity")
                    for role in ROLES)
    if installed:
        required.add("signed.bundle")
    files = set()
    links = {}
    for path in root.rglob("*"):
        name = path.relative_to(root).as_posix()
        if path.is_symlink():
            links[name] = str(path.readlink())
            if (links[name] != LINKS.get(name)
                    or not path.resolve(strict=True).is_relative_to(root.resolve() / "plugin")):
                raise ValueError(f"unexpected adapter link {name}")
            continue
        if path.is_dir():
            continue
        if not path.is_file() or path.stat().st_nlink != 1 or not path.stat().st_size:
            raise ValueError(f"invalid package file {name}")
        files.add(name)
        if name == ENGINE or installed and name == "signed.bundle":
            continue
        if name in expected:
            if json.loads(path.read_bytes()) != expected[name]:
                raise ValueError(f"incorrect command registration {name}")
            continue
        if name in MANIFESTS:
            meta = json.loads(path.read_bytes())
            if meta.get("name") != "deliver" or meta.get("version") != version_for(name, sequence):
                raise ValueError(f"incorrect package metadata {name}")
        elif name not in schemas and path.suffix != ".md":
            raise ValueError(f"unexpected package file {name}")
        text = path.read_text()
        if FORBIDDEN.search(name) or FORBIDDEN.search(text) or "/DELIVER_PREFIX" in text:
            raise ValueError(f"unsupported reference in {name}")
    if links != LINKS or files != required:
        raise ValueError(f"unexpected native inventory {sorted(files ^ required)}")


def binary_target(data):
    """Rust releases are thin Mach-O executables or little-endian ELF64."""
    if len(data) >= 32 and data[:4] == b"\xcf\xfa\xed\xfe" and data[12:16] == b"\x02\0\0\0":
        cpu = int.from_bytes(data[4:8], "little")
        if cpu in (0x1000007, 0x100000c):
            return "macos-" + ("x86_64" if cpu == 0x1000007 else "aarch64")
    if len(data) >= 64 and data[:7] == b"\x7fELF\x02\x01\x01" and data[16:18] in (b"\x02\0", b"\x03\0"):
        cpu = int.from_bytes(data[18:20], "little")
        if cpu in (62, 183):
            return "linux-" + ("x86_64" if cpu == 62 else "aarch64")
    raise ValueError("unsupported native binary format or CPU")


def require_native(data):
    target = binary_target(data)
    machine = platform.machine()
    arch = "aarch64" if machine == "arm64" else machine
    system = "macos" if sys.platform == "darwin" else sys.platform
    if target != f"{system}-{arch}":
        raise ValueError(f"target mismatch: {target} on {system}-{arch}")
    return target


def stage(binary, dest, prefix=None, *, sequence=1):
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
        with engine.open("rb") as stream:
            require_native(stream.read(64))
        with tempfile.TemporaryDirectory() as home:
            report = subprocess.check_output(
                [engine, "doctor"], env=dict(PATH=home, HOME=home), cwd=home, timeout=15
            )
            if json.loads(report).get("runtime") != "rust":
                raise ValueError("native build required, omit legacy-compat")
            mode = subprocess.check_output(
                [engine, "mode"], env=dict(PATH=home, HOME=home, DELIVER_ENGINE="legacy"),
                cwd=home, timeout=15
            )
            if json.loads(mode) != {"mode": "enforce"}:
                raise ValueError("Deliver 3 requires enforce mode")
        # Never include unrelated local drafts or another skill from the checkout.
        for name in (
            *(f"skills/deliver/{item}" for item in SKILL_FILES),
            *(f"agents/deliver-{role}.md" for role in ROLES),
            *(f"docs/{item}.md" for item in DOCS),
        ):
            src = ROOT / name
            if src.resolve(strict=True) != src:
                raise ValueError(f"redirected package input {name}")
            out = package / name
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(rewrite(src, src.read_text()))
        (package / "docs/diagnostics.md").write_text(
            '# Diagnostics\n\nRun `"$D" doctor`. Check local_tools, client_ready and publication_ready separately. Verify hook trust in the client before using chat decisions.\n'
            'Codex supports terminal decisions without the optional hook. In Claude use a plugin session. '
            'For direct calls to the release binary use `doctor --host kimi-code` or `doctor --host antigravity` for those clients.\n'
        )
        (package / "docs/reliability.md").write_text(
            '# Local metrics\n\nRun `"$D" metrics` to read the shared Git metrics directory. See `"$D" metrics --help` for filters.\n'
        )
        (package / "schemas").mkdir()
        for name in SCHEMAS:
            schema = ROOT / "schemas" / (name + ".schema.json")
            shutil.copyfile(schema, package / "schemas" / schema.name)
        for name, source in MANIFESTS.items():
            value = json.loads((ROOT / source).read_bytes())
            if value.get("name") != "deliver" or value.get("version") != VERSION:
                raise ValueError(f"incorrect source metadata {source}")
            value["version"] = version_for(name, sequence)
            path = dest / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(value, indent=2) + "\n")
        for name, value in registrations(prefix).items():
            path = dest / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(value, indent=2) + "\n")
        for host in ("codex", "kimi"):
            skill = dest / host / "skills/deliver"
            shutil.copytree(package / "skills/deliver", skill)
        for name, target in LINKS.items():
            (dest / name).symlink_to(target)
        ag = dest / "antigravity"
        subprocess.run(
            [
                "bash",
                ROOT / "scripts/render-antigravity-agents.sh",
                package / "agents",
                ag / "agents",
            ],
            check=True,
        )
        verify_tree(dest, prefix, sequence=sequence)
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
    parser.add_argument("--sequence", type=int, default=1)
    args = parser.parse_args()
    print(stage(args.binary, args.dest, args.prefix, sequence=args.sequence))
