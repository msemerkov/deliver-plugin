"""Read-only local client discovery on Apple silicon. No prompts or model traffic."""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import shutil
import signal
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hosts122 as host
from stage123 import VERSION, registrations, stage

CODEX = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex")
HOSTS = ("claude", "codex", "kimi", "agy")
LIMITS = {
    "claude": "Inline package only. No marketplace update or live session.",
    "codex": "No hook trust changes or chat decisions.",
    "kimi": "ACP command discovery only. No prompt or live tool execution.",
    "agy": "Plugin validation only. No GUI or live agent session.",
}


def check(ok, message):
    if not ok:
        raise ValueError(message)


def discover(name, cli, release):
    if name == "claude":
        info = json.loads(host.command(cli, "--plugin-dir", release / "plugin", "plugin", "list", "--json"))
        item, = [v for v in info if v["id"] == "deliver@inline" and v["enabled"]]
        check(item["version"] == VERSION + "+1", "wrong Claude plugin version")
        return dict(discovery="plugin list", plugin_version=item["version"], guard="PreToolUse")
    if name == "agy":
        rows = json.loads(host.command(cli, "plugin", "list", "--json"))
        item, = [v for v in rows if v["name"] == "deliver" and v["enabled"]]
        check(item["version"] == VERSION, "wrong Antigravity plugin version")
        result = json.loads(host.command(cli, "plugin", "validate", release / "antigravity", "--strict", "--json"))
        check(result["components"]["skills"] == 1 and result["components"]["agents"] == 5,
              "wrong installed components")
        check(all(x["severity"] == "note" for x in result["findings"]), "plugin validation failed")
        return dict(discovery="plugin list + strict", plugin_version=item["version"], guard="manual")
    if name == "kimi":
        check(host.rpc(name), "missing skill:deliver")
        return dict(discovery="ACP skill:deliver", guard="PreToolUse Write/Edit")
    item = host.rpc(name, installed_skill=release / "codex/skills/deliver/SKILL.md")
    source = host.home / ".codex/hooks.json"
    expected = registrations(release)["codex/hooks.json"]
    command = expected["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
    check(not source.is_symlink() and json.loads(source.read_bytes()) == expected,
          "changed Codex registration")
    check(item.get("eventName") == "userPromptSubmit" and item.get("enabled") is True,
          "missing enabled UserPromptSubmit")
    check(item.get("sourcePath") == str(source) and item.get("command") == command,
          "unexpected Codex hook source or command")
    return dict(discovery="app-server skills/list + hooks/list", guard="manual", trust=item["trustStatus"])


def entrypoint(name, release):
    plugin = {
        "claude": release / "plugin",
        "codex": host.home / ".codex/skills/deliver",
        "kimi": host.home / ".kimi-code/skills/deliver",
        "agy": host.home / ".gemini/config/plugins/deliver",
    }[name]
    binary = plugin / "bin/deliver-engine"
    check(binary.samefile(release / "plugin/bin/deliver-engine"), "unexpected engine")
    check(json.loads(host.command(binary, "mode")) == {"mode": "enforce"}, "wrong mode")
    adapter = {"agy": "antigravity", "kimi": "kimi-code"}.get(name, name)
    env = {"CLAUDE_PLUGIN_ROOT": str(plugin)} if name == "claude" else {}
    report = json.loads(host.command(binary, "doctor", "--host", adapter, **env))
    check(report["runtime"] == "rust" and report["host"] == adapter, "wrong adapter")
    if name == "claude":
        check(report["checks"]["claude_hooks_manifest"], "missing Claude hooks")
    elif name == "codex":
        check(report["checks"]["codex_install"], "missing Codex registration")
    else:
        check(report["client_ready"], "incomplete registration")
    return dict(mode="enforce", adapter=adapter)


def prepare(base, options):
    host.root = base
    host.repo, host.home, host.tools = base / "repo", base / "home", base / "tools"
    host.options = options
    for directory in (host.repo, host.home, host.tools):
        directory.mkdir(mode=0o700)
    for name in "git sh cat env uname pwd dirname basename date stat sed cp mv ln mkdir mktemp rm true node".split():
        if path := shutil.which(name):
            (host.tools / name).symlink_to(path)
    # No client sees the caller's profile. Allow only the client binaries and
    # the Kimi module directory beneath /Users. Deny even loopback networking.
    allow = []
    for name in HOSTS:
        path = getattr(options, name)
        if path and path.is_file():
            allow.append(f"(literal {json.dumps(str(path))})")
            if name == "kimi" and path.name == "main.mjs" and path.parent.name == "dist" and path.parent.parent.name == "kimi-code":
                allow.append(f"(subpath {json.dumps(str(path.parent.parent))})")
    host.policy = f"""(version 1)(allow default)(deny network*)
        (deny file-write*)(allow file-write* (subpath (param "ROOT")) (literal "/dev/null"))
        (deny file-read-data (subpath "/Users"))(allow file-read-data {' '.join(allow)} (literal "/dev/null"))"""
    release = base / "release"
    stage(options.engine, release)
    for path in (".codex", ".kimi-code", ".gemini/config/plugins", ".claude"):
        (host.home / path).mkdir(parents=True)
    (host.home / ".codex/skills").symlink_to(release / "codex/skills")
    shutil.copyfile(release / "codex/hooks.json", host.home / ".codex/hooks.json")
    (host.home / ".kimi-code/skills").symlink_to(release / "kimi/skills")
    (host.home / ".gemini/config/plugins/deliver").symlink_to(release / "antigravity")
    guard = (release / "kimi/guard.json").read_text().strip()
    (host.home / ".kimi-code/config.toml").write_text(
        'hooks = [{event="PreToolUse", matcher="^(Write|Edit)$", command=' + guard + ', timeout=10}]\n'
        '''default_model="fixture"
[providers.fixture]
type="openai"
base_url="http://127.0.0.1:1/v1"
api_key="fixture"
[models.fixture]
provider="fixture"
model="fixture"
max_context_size=64000
''')
    host.command("git", "init", "-qb", "main")
    return release


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", required=True, type=Path)
    for name in HOSTS:
        parser.add_argument("--" + name, type=Path, default=shutil.which(name) or (CODEX if name == "codex" else None))
    options = parser.parse_args()
    if not __debug__ or sys.platform != "darwin" or platform.machine() != "arm64":
        parser.error("requires native macOS arm64 with sandbox-exec and Python assertions")
    for name in HOSTS:
        path = getattr(options, name)
        if path:
            setattr(options, name, path.resolve())
    results = {}
    with tempfile.TemporaryDirectory() as tmp:
        release = prepare(Path(tmp).resolve(), options)
        for name in HOSTS:
            cli = getattr(options, name)
            entry = results[name] = dict(ok=False, limitation=LIMITS[name])
            if not cli or not cli.is_file():
                entry["reason"] = "missing_cli"
                continue
            try:
                entry["version"] = host.command(cli, "--version").strip()
                entry.update(discover(name, cli, release))
                entry.update(entrypoint(name, release))
                entry["ok"] = True
            except Exception as error:
                entry["reason"] = type(error).__name__
                print(name, error, file=sys.stderr)
    print(json.dumps(dict(platform="macos-arm64", clients=results, version=VERSION,
                          engine_sha256=hashlib.sha256(options.engine.read_bytes()).hexdigest(),
                          scope="isolated discovery and registered engine launch",
                          network=False, model_requests=0), sort_keys=True, indent=2))
    return int(not all(item["ok"] for item in results.values()))


if __name__ == "__main__":
    signal.alarm(240)
    sys.exit(main())
