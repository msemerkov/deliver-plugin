"""Opt-in Codex registration. Preserve unrelated hooks and back up the original."""
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from deliver_engine.decisions import codex_command, codex_config, registered
from deliver_engine.store import atomic


def install():
    path = codex_config()
    if path.is_symlink():
        raise ValueError(f"refusing to replace symlink: {path}")
    if registered():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {}
    if path.exists():
        original = path.read_bytes()
        data = json.loads(original)
    groups = data.setdefault("hooks", {}).setdefault("UserPromptSubmit", [])
    if not isinstance(groups, list):
        raise ValueError("invalid UserPromptSubmit format")
    groups.append({"hooks": [{"type": "command", "command": codex_command(), "timeout": 20}]})
    if path.exists():
        backup = path.with_suffix(".json.before-deliver")
        if not backup.exists():
            with backup.open("xb") as f:
                f.write(original)
        if path.read_bytes() != original:
            raise ValueError("hooks.json changed during installation")
    atomic(path, data)


if __name__ == "__main__":
    try:
        install()
    except (ValueError, AttributeError, OSError) as exc:
        sys.exit(f"[codex] chat hook installation failed: {exc}")
    print(f"[codex] UserPromptSubmit registered in {codex_config()}. Review host hook permissions.")
