"""Build #121 from pinned inputs, without running target binaries or using the network."""
import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path
import py_compile
import shutil
import sys
import subprocess
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
REF = "72239d5831256c8a9e9bacc83c49cdbfcff894c4"
VERSION = "3.13.18+20261215"
RUNTIMES = {
    "x86_64-apple-darwin": "f42a1c210e73a27dcbecb5bafc0ef6733b5d9f2606c73fc714ecef3e3428cfc0",
    "aarch64-apple-darwin": "d48c41b0e03bb060c3a87e18b00e4b1947671fb0286fa6c9066e1637f40c82c8",
    "aarch64-unknown-linux-gnu": "6ba18019c976442543df14609e3c8d32943a85dff417900cea3fc9290a61748d",
    "x86_64-unknown-linux-gnu": "ff74eb4cbfedf13968cb04545b4626bbcd1c05bf976f7dbaa625cb5143ef44b7",
}
PYTHON = '"$ROOT/runtime/bin/python3.13" -IBS'
LOCATE = 'ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"'
REQUIRE = '''for tool in git jq sed date stat cat basename dirname; do
  command -v "$tool" >/dev/null || { echo "Deliver requires $tool" >&2; exit 2; }
done'''


def unpack(stream, root, runtime=False):
    with tarfile.open(fileobj=stream) as archive:
        for member in archive:
            if not member.isfile():
                continue
            path = Path(member.name)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError(member.name)
            if runtime:
                path = path.relative_to("python")
                if path.parts[:2] == ("lib", "python3.13"):
                    if path.parts[2] in ("site-packages", "ensurepip", "idlelib", "tkinter", "turtledemo"):
                        continue
                elif str(path) not in ("bin/python3.13", "lib/libpython3.13.dylib", "lib/libpython3.13.so.1.0"):
                    continue
            dest = root / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(archive.extractfile(member).read())
            dest.chmod(0o755 if member.mode & 0o111 else 0o644)


def replace(path, old, new):
    text = path.read_text()
    if text.count(old) != 1:
        raise ValueError(f"Unrecognized source in {path.name}: {old}")
    path.write_text(text.replace(old, new))


def adapt(root):
    # Only the extracted 2.8.0 snapshot is modified. Keep installed paths stable.
    (root / "libexec").mkdir()
    for name in ("deliver-engine", "deliver-metrics"):
        path = root / "bin" / name
        entry = root / "libexec" / (name + ".py")
        entry.write_text(path.read_text().split("\n", 1)[1])
        path.write_text(f"""#!/usr/bin/env bash
set -eu
{LOCATE}
if [ ! -x "$ROOT/runtime/bin/python3.13" ]; then
  echo "Missing bundled Python. Restore the complete Deliver bundle." >&2
  exit 127
fi
exec {PYTHON} "$ROOT/libexec/{name}.py" "$@"
""")
    replace(root / "bin/lint-spec.sh", 'python3 - "$spec_path"', LOCATE + '\n' + PYTHON + ' - "$spec_path"')
    replace(root / "bin/merge-review-reports.sh", "exec python3 -IB", LOCATE + "\nexec " + PYTHON)
    scripts = root / "scripts"
    # Render once on the build host, including when cross-packaging Linux.
    render = scripts / "render-antigravity-agents.sh"
    subprocess.run(["bash", render, root / "agents", root / "adapters/antigravity/agents"], check=True)
    render.unlink()
    shutil.copyfile(HERE / "preflight.py", scripts / "preflight.py")
    install = scripts / "install.sh"
    header, marker, _ = install.read_text().partition("install_skill_dir() {")
    if not marker:
        raise ValueError("Unrecognized installer")
    install.write_text(header + 'exec ' + PYTHON + ' "$ROOT/scripts/preflight.py" "$TARGET" "$CHAT_APPROVALS"\n')
    replace(install, "set -euo pipefail", 'set -euo pipefail\ncommand -v dirname >/dev/null || { echo "Missing required tool: dirname" >&2; exit 1; }')
    replace(root / "hooks/hooks.json", "python3 -I", r'\"${CLAUDE_PLUGIN_ROOT}/runtime/bin/python3.13\" -IBS')
    # The host treats 127 as non-blocking. Map failures outside Bash as well.
    manifest = root / "hooks/hooks.json"
    data = json.loads(manifest.read_text())
    data["hooks"]["PreToolUse"][0]["hooks"][0]["command"] += " || exit 2"
    shutil.copyfile(HERE / "review_stop.py", root / "hooks/review_stop.py")
    fallback = json.dumps({"continue": False, "stopReason": "Deliver: review validator unavailable.",
                           "systemMessage": "Deliver: do not accept the report. Restore the bundled runtime."})
    data["hooks"]["SubagentStop"][0]["hooks"][0]["command"] = (
        '"${CLAUDE_PLUGIN_ROOT}/runtime/bin/python3.13" -IBS "${CLAUDE_PLUGIN_ROOT}/hooks/review_stop.py" '
        '|| { rc=$?; if [ "$rc" = 42 ]; then exit 2; fi; '
        f"printf '%s\\n' '{fallback}'; }}")
    replace(root / "hooks/validate-review-json.sh",
            'stop_hook_active=$(jq -r \'.stop_hook_active // false\' <<<"$input" 2>/dev/null || echo false)\n'
            '[ "$stop_hook_active" != "true" ] || exit 0\n', "")
    replace(root / "hooks/validate-review-json.sh",
            """agent_type=$(jq -r '.agent_type // empty' <<<"$input" 2>/dev/null || true)""",
            """agent_type=$(jq -r '.agent_type // empty' <<<"$input") || exit 2""")
    review = root / "skills/deliver/references/review.md"
    if not review.exists():
        review = root / "skills/deliver/SKILL.md"
    if review.exists():
        replace(review, "Validate reports via `SubagentStop` or `<plugin_root>/bin/validate-review-json.sh <report_path>`",
                "Always run `<plugin_root>/bin/validate-review-json.sh <report_path>` on each assigned report "
                "after the reviewer returns, even after SubagentStop. Stop if the returned path is absent, "
                "differs from the assignment, or validation fails or cannot run. A completion notification "
                "alone does not establish a valid report")
    manifest.write_text(json.dumps(data, indent=2) + "\n")
    engine = root / "lib/deliver_engine"
    shutil.copyfile(HERE / "codex_trust.py", engine / "codex_trust.py")
    replace(engine / "diagnostics.py", '        checks["codex_hook_registered"] = decisions.registered()',
            '''        from . import codex_trust
        checks["codex_hook_registered"] = decisions.registered()
        details["codex_hook"] = codex_trust.diagnose(checks["codex_hook_registered"])
        checks["codex_hook_trusted"] = details["codex_hook"]["status"] == "trusted"''')
    replace(engine / "decisions.py", 'return "python3 -I " + shlex.quote(str(HOOK)) + " codex"',
            'return shlex.join([str(ROOT / "runtime/bin/python3.13"), "-IBS", str(HOOK), "codex"])')
    replace(engine / "diagnostics.py", '("git", "bash", "jq", "python3")',
            '("git", "bash", "jq", "sed", "date", "stat", "cat", "basename", "dirname", "ln")')
    replace(engine / "diagnostics.py", '    details = {}',
            '''    checks["python3"] = Path(sys.executable).samefile(ROOT / "runtime/bin/python3.13")
    details = dict(runtime="bundled", local_tools=all(checks.values()))''')
    for hook in ("guard-main-checkout.sh", "validate-review-json.sh"):
        replace(root / "hooks" / hook, "set -euo pipefail", "set -euo pipefail\n" + REQUIRE)
    replace(root / "hooks/guard-main-checkout.sh", 'if [ "$rc" -eq 2 ]; then',
            'if [ "$rc" -ne 0 ] && [ "$rc" -ne 2 ]; then exit 2; fi\nif [ "$rc" -eq 2 ]; then')
    replace(root / "bin/check-main-checkout.sh", "set -euo pipefail", "set -euo pipefail\n" + REQUIRE)


def bytecode(root):
    # Checked hashes keep the cache independent of archive mtimes. Use a
    # stable logical filename in code objects, never the temporary build path.
    if sys.version_info[:2] != (3, 13):
        raise ValueError("Build bytecode with CPython 3.13")
    for folder in (root / "lib", root / "runtime/lib/python3.13"):
        for path in sorted(folder.rglob("*.py")):
            py_compile.compile(str(path), dfile="deliver/" + path.relative_to(root).as_posix(),
                               doraise=True, invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)


def pack(root, output):
    with output.open("xb") as stream, gzip.GzipFile(filename="", fileobj=stream, mode="wb", mtime=0) as zipped:
        with tarfile.open(fileobj=zipped, mode="w") as archive:
            for path in sorted(root.rglob("*")):
                if path.is_file():
                    info = tarfile.TarInfo("deliver/" + path.relative_to(root).as_posix())
                    info.mode = 0o755 if path.stat().st_mode & 0o111 else 0o644
                    info.size = path.stat().st_size
                    with path.open("rb") as file:
                        archive.addfile(info, file)


def build(target, runtime, output):
    data = runtime.read_bytes()
    if hashlib.sha256(data).hexdigest() != RUNTIMES[target]:
        raise ValueError("Unexpected runtime SHA-256 for " + target)
    source = subprocess.check_output(["git", "archive", REF, ".claude-plugin", "adapters", "agents",
                                      "bin", "docs", "hooks", "lib", "schemas", "scripts", "skills"], cwd=HERE.parents[1])
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        unpack(io.BytesIO(source), root)
        unpack(io.BytesIO(data), root / "runtime", runtime=True)
        adapt(root)
        bytecode(root)
        (root / "BUILD").write_text(f"prototype 121\ndeliver {REF}\nCPython {VERSION} {target} {RUNTIMES[target]}\n")
        pack(root, output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=RUNTIMES)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(args.target, args.runtime, args.output)
    print(hashlib.sha256(args.output.read_bytes()).hexdigest(), args.output)
