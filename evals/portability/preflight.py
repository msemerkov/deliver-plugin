"""Private installer for the experimental archives. Never imported by the stock installer."""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
from deliver_engine.decisions import codex_command, codex_config
from deliver_engine.store import atomic

TOOLS = "git jq bash sed date stat cat basename dirname ln".split()
SKILL = Path("skills/deliver/SKILL.md")
LINKS = {name: name for name in ("bin", "lib", "docs", "schemas")}
ANTI = dict(LINKS, skills="skills", agents="adapters/antigravity/agents",
            **{"plugin.json": "adapters/antigravity/plugin.json"})
PLUGIN = "deliver@deliver-local"


def check(dest, links):
    if dest.is_symlink() or (dest.exists() and not dest.is_dir()):
        raise ValueError(f"Unexpected installation directory: {dest}")
    for name in links:
        path = dest / name
        if path.exists() and not path.is_symlink():
            raise ValueError(f"Preserve local files before installation: {path}")


def antigravity(dest):
    # During conversion of legacy links keep the pointer on the previous tree.
    dest.mkdir(parents=True, exist_ok=True)
    pointer = dest / ".deliver-root"
    old = (dest / "bin").resolve().parent if (dest / "bin").is_symlink() else ROOT
    if not pointer.is_symlink():
        pointer.symlink_to(old)
    with tempfile.TemporaryDirectory(dir=dest) as stage:
        for name, target in ANTI.items():
            if not (ROOT / target).exists():
                raise ValueError(f"Incomplete bundle: {target}")
            staged = Path(stage) / name
            staged.symlink_to(Path(pointer.name) / target)
            os.replace(staged, dest / name)
        staged = Path(stage) / "current"
        subprocess.run(["ln", "-s", ROOT, staged], check=True)
        os.replace(staged, pointer)


def codex_plan(config, opt_in):
    dest = config.parent / SKILL.parent
    entry = dest / "SKILL.md"
    previous = None
    if (dest / "bin").is_symlink():
        previous = (dest / "bin").resolve().parent
    if entry.is_symlink() or (entry.exists() and
            (not entry.is_file() or entry.read_bytes() != ((previous or ROOT) / SKILL).read_bytes())):
        raise ValueError(f"Save the locally edited Codex skill before updating: {entry}")
    if config.is_symlink():
        raise ValueError(f"Refusing a linked hook file: {config}")
    original = config.read_bytes() if config.exists() else None
    data = json.loads(original) if original is not None else {}
    groups = data.setdefault("hooks", {}).setdefault("UserPromptSubmit", [])
    if not isinstance(groups, list):
        raise ValueError("Invalid UserPromptSubmit")
    matches = [h for group in groups for h in group.get("hooks", [])
               if "chat-gate.py" in h.get("command", "")]
    command = codex_command()
    if matches:
        prior = shlex.join([str(previous / "runtime/bin/python3.13"), "-IBS",
                            str(previous / "hooks/chat-gate.py"), "codex"]) if previous else None
        hook = matches[0]
        if (len(matches) != 1 or hook.get("type") != "command"
                or hook["command"] not in (command, prior)):
            raise ValueError("Review the existing chat-gate.py registration before switching bundles.")
        if hook["command"] == command:
            return None
        hook["command"] = command
    elif opt_in:
        groups.append({"hooks": [{"type": "command", "command": command, "timeout": 20}]})
    else:
        return None
    return original, data


def write_hooks(config, plan):
    original, data = plan
    if (config.is_symlink() or
            (config.read_bytes() if config.exists() else None) != original):
        raise ValueError("hooks.json changed during installation")
    backup = config.with_suffix(".json.before-deliver")
    if original is not None and not backup.exists():
        with backup.open("xb") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(original)
    atomic(config, data)


def skill(dest, links, config=None, plan=None):
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest) as stage:
        staged = Path(stage)
        for name, path in links.items():
            (staged / name).symlink_to(ROOT / path)
        names = list(links)
        # 2.7 has no references directory. Retire only a managed 2.8 link.
        refs = dest / "references"
        if ("references" not in links and refs.is_symlink() and (dest / "bin").is_symlink()
                and refs.resolve() == (dest / "bin").resolve().parent / "skills/deliver/references"):
            names.append("references")
        if config:
            (staged / "SKILL.md").write_bytes((ROOT / SKILL).read_bytes())
            names.append("SKILL.md")
        changed = []
        try:
            for name in names:
                path = dest / name
                if path.is_symlink() or path.exists():
                    shutil.copy2(path, staged / ("old-" + name), follow_symlinks=False)
                if name == "references" and name not in links:
                    path.unlink()
                else:
                    os.replace(staged / name, path)
                changed.append(name)
            if plan:
                write_hooks(config, plan)
        except BaseException:
            for name in reversed(changed):
                backup = staged / ("old-" + name)
                if backup.is_symlink() or backup.exists():
                    os.replace(backup, dest / name)
                else:
                    (dest / name).unlink()
            raise


def claude():
    if not shutil.which("claude"):
        print("[claude] SKIP: claude CLI not found in PATH", file=sys.stderr)
        return

    def cli(*args):
        return subprocess.run(["claude", "plugin", *args], capture_output=True, text=True, check=True).stdout

    version = json.loads((ROOT / ".claude-plugin/plugin.json").read_text())["version"]
    try:
        cli("marketplace", "add", str(ROOT))
    except subprocess.CalledProcessError:
        cli("marketplace", "update", "deliver-local")
    installed = any(p.get("id") == PLUGIN for p in json.loads(cli("list", "--json")))
    cli("update" if installed else "install", PLUGIN)
    found = [p for p in json.loads(cli("list", "--json")) if p.get("id") == PLUGIN]
    if len(found) != 1 or not found[0].get("enabled") or found[0].get("version") != version:
        raise ValueError(f"Claude did not activate {PLUGIN} {version}")
    print(f"[claude] OK ({PLUGIN} {version})")


def main(target, chat):
    for tool in TOOLS:
        if not shutil.which(tool):
            raise ValueError(f"Missing required tool: {tool}")
    home = Path.home()
    config = codex_config()
    anti = home / ".gemini/config/plugins/deliver"
    kimi_dirs = [home / brand / SKILL.parent for brand in (".kimi-code", ".kimi")]
    links = dict(LINKS, templates="skills/deliver/templates", agents="agents")
    if (ROOT / "skills/deliver/references").is_dir():
        links["references"] = "skills/deliver/references"
    kimi_links = dict(links, **{"SKILL.md": SKILL})
    if target not in ("all", "claude", "antigravity", "codex", "kimi-code", "kimi"):
        raise ValueError(f"Unknown target: {target}")
    if target in ("codex", "all"):
        check(config.parent / SKILL.parent, links)
        plan = codex_plan(config, chat == "1")
    if target in ("kimi-code", "kimi", "all"):
        for dest in kimi_dirs:
            check(dest, kimi_links)
    if target in ("antigravity", "all"):
        check(anti, [*ANTI, ".deliver-root"])
    if target in ("claude", "all"):
        claude()
    if target in ("antigravity", "all"):
        antigravity(anti)
    if target in ("codex", "all"):
        skill(config.parent / SKILL.parent, links, config, plan)
    if target in ("kimi-code", "kimi", "all"):
        for dest in kimi_dirs:
            skill(dest, kimi_links)


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except subprocess.CalledProcessError as exc:
        print(exc.stderr or exc, file=sys.stderr)
        sys.exit(exc.returncode)
    except (ValueError, AttributeError, TypeError, OSError) as exc:
        sys.exit(str(exc))
