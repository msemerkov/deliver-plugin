"""Install signed native artifacts into disposable host homes with no interpreter on PATH."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "evals/portability"))
from test_update123 import keypair, pack, seal, bootstrap, writable
import stage123

ENGINE = Path(os.environ.get("DELIVER_TEST_ENGINE", ROOT / "engine-rs/target/release/deliver-engine"))
UPDATE = Path(os.environ.get("DELIVER_TEST_UPDATER", ROOT / "updater-rs/target/release/deliver-update"))
REFERENCE = "72239d5831256c8a9e9bacc83c49cdbfcff894c4"  # deliver--v2.8.0


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class DeltaReview(unittest.TestCase):
    def test_unchanged_major(self):
        with tempfile.TemporaryDirectory() as temp:
            stage = Path(temp).resolve() / "stage"
            stage123.stage(ENGINE, stage)
            for root in (ROOT, stage / "plugin", stage / "antigravity"):
                for role in ("code", "correctness", "spec"):
                    path = root / f"agents/deliver-{role}-reviewer.md"
                    text = " ".join(path.read_text().replace("`", "").replace("*", "").split())
                    delta = text.partition("## Delta review")[2].partition("## Report format")[0]
                    unchanged = delta.partition("Unchanged lines:")[2]
                    # Require an affirmative rule. A ban on new MAJORs names both severities too.
                    self.assertRegex(
                        unchanged,
                        r"(?i)\b(?:report|raise|flag|surface)\b[^.]*\bconfirmed\b[^.]*"
                        r"(?:MAJOR (?:or|and) BLOCKER|BLOCKER (?:or|and) MAJOR)\b",
                        f"unchanged MAJOR suppressed in {path}",
                    )
                    self.assertNotRegex(unchanged, r"(?i)only BLOCKER|never add new MAJOR", path)
                    self.assertRegex(unchanged, r"(?i)(?:never|do not|no|exclude|skip)\b[^.]*\bMINOR\b", path)
                    self.assertIn("re-open only those still unresolved", delta, path)
                    self.assertIn("issues of any severity", delta, path)
                    self.assertRegex(text, r'zero BLOCKER and zero MAJOR issues[^.]*otherwise "OBJECTIONS"', path)
                    if role == "correctness":
                        self.assertIn("Never emit PLAUSIBLE with severity BLOCKER or MAJOR", text, path)


class Install(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        key, rescue = base / "key", base / "recovery"
        cls.key = key
        keypair(key)
        keypair(rescue)
        cls.kit = base / "kit"
        cls.kit.write_bytes(bootstrap(UPDATE, key.with_suffix(".der"), rescue.with_suffix(".der"), 1))
        cls.bundles = [base / str(i) for i in [1, 2]]
        for i, bundle in enumerate(cls.bundles, 1):
            seal(pack(ENGINE, i), key, bundle)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.addCleanup(writable, self.root)
        self.home = self.root / "user"
        self.home.mkdir(mode=0o700)
        self.store = self.root / "owner's store"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.env = dict(HOME=str(self.home), PATH=str(self.bin))
        self.skill = self.home / ".codex/skills/deliver"
        self.hooks = self.home / ".codex/hooks.json"
        self.kimi = self.home / ".kimi-code/config.toml"

    def invoke(self, *args, fail=False, **env):
        p = subprocess.run(args, cwd=self.root, env=dict(self.env, **env),
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode == 0, not fail, p)
        return p

    def install(self, target="codex", version=1, chat=False, **kw):
        args = ["/bin/sh", ROOT / "scripts/install.sh", "--updater", UPDATE,
                "--updater-sha256", sha(UPDATE), "--store", self.store, "--target", target,
                "--bundle", self.bundles[version-1]]
        if version == 1:
            args += ["--kit", self.kit, "--kit-sha256", sha(self.kit)]
        if chat:
            args.append("--chat-approvals")
        return self.invoke(*args, **kw)

    def install_reference(self, target, *, chat=False):
        """Only the disposable 2.8 source tree uses Bash and Python."""
        old = self.root / "source tree"
        old.mkdir()
        archive = subprocess.run(
            ["git", "--no-replace-objects", "archive", "--format=tar", REFERENCE, "--",
             ".claude-plugin", "adapters/antigravity", "agents", "bin", "docs", "hooks",
             "lib", "schemas", "skills", "scripts/install.sh", "scripts/install-chat-hook.py",
             "scripts/render-antigravity-agents.sh"],
            cwd=ROOT, env=dict(HOME=str(self.home), PATH=os.environ["PATH"],
                               GIT_CONFIG_NOSYSTEM="1", GIT_NO_LAZY_FETCH="1",
                               GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0"),
            stdout=subprocess.PIPE, check=True, timeout=30)
        with tarfile.open(fileobj=io.BytesIO(archive.stdout), mode="r:") as tree:
            self.assertTrue(all(entry.isdir() or entry.isfile() for entry in tree))
            tree.extractall(old, filter="data")
        self.assertEqual(json.loads((old / ".claude-plugin/plugin.json").read_bytes())["version"], "2.8.0")
        tools = self.root / "reference-bin"
        tools.mkdir()
        (tools / "python3").symlink_to(sys.executable)
        if target == "all":
            # Never discover a real Claude installation on the test host.
            cli = tools / "claude"
            cli.write_text('#!/bin/sh\ncase "$*" in\n'
                           '  "plugin marketplace add "*) printf "%s\\n" "$4" > "$HOME/market" ;;\n'
                           '  "plugin install deliver@deliver-local") ln -s "$(cat "$HOME/market")" "$HOME/cache" ;;\n'
                           '  *) exit 2 ;;\nesac\n')
            cli.chmod(0o700)
        path = f"{tools}:/usr/bin:/bin"
        args = ["/bin/bash", old / "scripts/install.sh", "--target", target]
        if chat:
            args.append("--chat-approvals")
        self.invoke(*args, PATH=path)
        self.assertTrue(self.skill.joinpath("lib").samefile(old / "lib"))
        self.assertEqual(self.skill.joinpath("SKILL.md").read_bytes(),
                         (old / "skills/deliver/SKILL.md").read_bytes())
        result = self.invoke(self.skill / "bin/deliver-engine", "steps", "light", PATH=path)
        self.assertIn("green loop", json.loads(result.stdout))
        return old

    def test_upgrade_archived_28(self):
        old = self.install_reference("all", chat=True)
        old_kimi = self.home / ".kimi/skills/deliver"
        gravity = self.home / ".gemini/config/plugins/deliver"
        self.assertTrue((self.home / "cache").samefile(old))
        for dest in [self.skill, old_kimi, gravity]:
            for name in ["bin", "lib", "schemas", "docs"]:
                self.assertTrue((dest / name).samefile(old / name))
        self.assertIn("subagent: true", (gravity / "agents/deliver-tester.md").read_text())
        group, = json.loads(self.hooks.read_bytes())["hooks"]["UserPromptSubmit"]
        self.assertEqual(shlex.split(group["hooks"][0]["command"]),
                         ["python3", "-I", str(old / "hooks/chat-gate.py"), "codex"])
        release = self.store / "releases/1/plugin"
        self.claude_stale_cache(self.home / "cache")
        self.install("all")
        self.assertTrue((self.home / "updated").exists())
        self.assertFalse(old_kimi.exists())
        for dest in [self.skill, self.kimi.parent / "skills/deliver", gravity]:
            self.assertTrue((dest / "bin/deliver-engine").samefile(release / "bin/deliver-engine"))
            self.assertFalse(os.path.lexists(dest / "lib"))
        group, = json.loads(self.hooks.read_bytes())["hooks"]["UserPromptSubmit"]
        self.assertEqual(shlex.split(group["hooks"][0]["command"]),
                         [str(self.skill / "bin/deliver-engine"), "chat-gate", "codex"])
        for root in [self.home / ".codex", self.home / ".kimi", self.home / ".gemini/config"]:
            backup, = (root / ".deliver-backups").glob("*/bin")
            self.assertTrue(backup.samefile(old / "bin"))

    def test_upgrade_archived_28_without_chat(self):
        self.install_reference("codex")
        self.assertFalse(self.hooks.exists())
        self.install()
        self.assertFalse(self.hooks.exists())
        self.assertTrue((self.skill / "bin/deliver-engine").samefile(
            self.store / "releases/1/plugin/bin/deliver-engine"))

    def test_all(self):
        cli = self.bin / "claude"
        listing = json.dumps([dict(id="deliver@deliver-local", version=stage123.VERSION + "+1",
                                   scope="user", enabled=True, installPath=str(self.store / "releases/1/plugin"))])
        cli.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >>"$HOME/client.log"\n'
                       'if [ "$*" = "plugin list --json" ]; then echo ' + shlex.quote(listing) + '; fi\n')
        cli.chmod(0o700)
        self.kimi.parent.mkdir()
        self.kimi.write_text('default_model="retain"\n')
        self.install("all")
        self.assertFalse(self.hooks.exists())
        self.assertIn("plugin install deliver@deliver-local", (self.home / "client.log").read_text())
        self.assertEqual((self.store / "marketplace/plugin").resolve(), self.store / "releases/1/plugin")
        self.assertIn("guard-main-checkout kimi", self.kimi.read_text())
        self.assertTrue(self.kimi.read_text().endswith('default_model="retain"\n'))
        for dest in [self.skill, self.kimi.parent / "skills/deliver", self.home / ".gemini/config/plugins/deliver"]:
            binary = dest / "bin/deliver-engine"
            self.assertEqual(sha(binary), sha(ENGINE))
            self.assertEqual(json.loads(self.invoke(binary, "mode").stdout), {"mode": "enforce"})
            self.assertFalse((dest / "lib").exists())
        self.assertFalse((self.skill / "SKILL.md").is_symlink())

    def claude_stale_cache(self, old):
        cli = self.bin / "claude"
        stale = json.dumps([dict(id="deliver@deliver-local", version="2.8.0",
                                 scope="user", enabled=True, installPath=str(old))])
        current = json.dumps([dict(id="deliver@deliver-local", version=stage123.VERSION + "+1",
                                   scope="user", enabled=True, installPath=str(self.store / "releases/1/plugin"))])
        cli.write_text('#!/bin/sh\ncase "$*" in\n'
                       '"plugin update deliver@deliver-local") echo updated > "$HOME/updated" ;;\n'
                       '"plugin list --json") if [ -f "$HOME/updated" ] && [ -z "$STUCK" ]; then echo '
                       + shlex.quote(current) + '; else echo ' + shlex.quote(stale) + '; fi ;;\nesac\n')
        cli.chmod(0o700)

    def test_claude_success_exit_with_stale_cache(self):
        self.claude_stale_cache(self.root / "stale")
        self.install("claude")
        self.assertTrue((self.home / "updated").exists())
        result = self.invoke(UPDATE, "register", self.store, "claude", STUCK="1", fail=True)
        self.assertIn("cache", result.stderr)

    def test_wrong_hook_even_with_matching_claude_version(self):
        self.install()
        cache = self.home / "cache"
        (cache / "hooks").mkdir(parents=True)
        (cache / "hooks/hooks.json").write_text("{}")
        listing = json.dumps([dict(id="deliver@deliver-local", version=stage123.VERSION + "+1",
                                   scope="user", enabled=True, installPath=str(cache))])
        cli = self.bin / "claude"
        cli.write_text('#!/bin/sh\nif [ "$*" = "plugin list --json" ]; then echo '
                       + shlex.quote(listing) + '; fi\n')
        cli.chmod(0o700)
        result = self.invoke(UPDATE, "register", self.store, "claude", fail=True)
        self.assertIn("cache", result.stderr)

    def claude_cache(self, cache, version):
        listing = json.dumps([dict(id="deliver@deliver-local", version=version,
                                   scope="user", enabled=True, installPath=str(cache))])
        cli = self.bin / "claude"
        cli.write_text('#!/bin/sh\nif [ "$*" = "plugin list --json" ]; then echo '
                       + shlex.quote(listing) + '; fi\n')
        cli.chmod(0o700)

    def test_post_update_preserves_first_registration_failure_and_checks_every_client(self):
        (self.bin / "git").symlink_to(shutil.which("git"))
        self.install("all")
        self.hooks.write_text("{broken")
        result = self.invoke(UPDATE, "register", "--store", self.store, "--target", "all",
                             "--chat-approvals", fail=True)
        self.assertIn("invalid Codex hooks.json", result.stderr)
        self.assertIn("--target all --chat-approvals", result.stderr)
        report = json.loads(result.stdout.splitlines()[-1])
        self.assertFalse(report["ok"])
        self.assertFalse(report["registration_ok"])
        clients = report["clients"]
        self.assertEqual(set(clients), {"codex", "kimi-code", "claude", "antigravity"})
        self.assertTrue(clients["antigravity"]["ok"])
        self.assertTrue(clients["kimi-code"]["ok"])
        self.assertFalse(clients["claude"]["ok"])
        self.assertFalse(clients["codex"]["ok"])
        self.assertIn("--chat-approvals", shlex.split(clients["codex"]["retry"]))
        self.assertEqual(self.hooks.read_text(), "{broken")

    def test_post_update_hook_and_login_are_independent(self):
        (self.bin / "git").symlink_to(shutil.which("git"))
        self.install(chat=True)
        cli = self.bin / "codex"
        cli.write_text("#!" + sys.executable + " -I\n" + r"""
import json, os, sys
from pathlib import Path
assert sys.argv[1:] == ["app-server"]
home = Path(os.environ["CODEX_HOME"])
path = home / "hooks.json"
command = json.loads(path.read_bytes())["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
for raw in sys.stdin:
    msg = json.loads(raw)
    if msg["method"] == "initialize":
        result = {}
    elif msg["method"] == "hooks/list":
        assert msg["params"]["cwds"] == [os.getcwd()]
        (home / "probe-cwd").write_text(os.getcwd())
        status = (home / "trust").read_text()
        hook = dict(eventName="userPromptSubmit", sourcePath=str(path), command=command,
                    enabled=True, trustStatus=status)
        result = dict(data=[dict(cwd=os.getcwd(), hooks=[hook])])
    elif msg["method"] == "account/read":
        assert msg["params"]["refreshToken"] is False
        result = dict(account=dict(type="chatgpt", email="private@example.org"))
    else:
        sys.exit(1)
    print(json.dumps(dict(id=msg["id"], result=result)), flush=True)
""")
        cli.chmod(0o700)
        before = self.hooks.read_bytes()
        for status in ("modified", "trusted"):
            (self.hooks.parent / "trust").write_text(status)
            proc = self.invoke(UPDATE, "doctor", "--host", "codex", "--store", self.store,
                               fail=status != "trusted", DELIVER_CODEX_CLI=str(cli))
            self.assertNotIn("private@example.org", proc.stdout + proc.stderr)
            client = json.loads(proc.stdout)["clients"]["codex"]
            self.assertEqual(client["model_login"], {"status": "signed_in", "source": "codex_account"})
            self.assertEqual(client["codex_hook"]["status"], status)
            hook = client["codex_hook"]
            self.assertEqual(hook["scope"], "release")
            self.assertEqual(hook["cwd"], str(self.store / "releases/1"))
            self.assertEqual(hook["cwd"], (self.hooks.parent / "probe-cwd").read_text())
            self.assertIn("deliver-engine doctor --host codex", hook["project_hint"])
            self.assertIn("checkout", hook["project_hint"])
            self.assertEqual(client["client_ready"], status == "trusted")
            for field in ("project_tools", "forge_access"):
                self.assertEqual(client[field]["reason"], "outside_project")
            self.assertEqual(self.hooks.read_bytes(), before)

    def test_post_update_signed_clients_and_recovery(self):
        (self.bin / "git").symlink_to(shutil.which("git"))
        self.install("all")
        release = self.store / "releases/1"
        manifest = json.loads((release / "antigravity/plugin.json").read_bytes())

        def probe(fail=False, **env):
            result = self.invoke(UPDATE, "doctor", "--store", self.store, "--host", "all",
                                 fail=fail, **env)
            report = json.loads(result.stdout)
            self.assertEqual(report["ok"], not fail)
            self.assertEqual(report["version"], manifest["version"])
            self.assertEqual(set(report["clients"]), {"codex", "kimi-code", "claude", "antigravity"})
            return report["clients"]

        # Absence of the Claude CLI must not hide the three healthy registrations.
        clients = probe(True)
        self.assertFalse(clients["claude"]["ok"])
        self.assertTrue(all(clients[h]["client_ready"] for h in ["codex", "kimi-code", "antigravity"]))
        cache = self.home / "cache"
        shutil.copytree(release / "plugin", cache)
        writable(cache)
        engine = cache / "bin/deliver-engine"
        engine.chmod(0o700)
        self.claude_cache(cache, manifest["version"] + "+1")
        self.invoke(UPDATE, "register", self.store, "claude")
        clients = probe()
        self.assertEqual(clients["claude"]["status"], "restart_required")
        self.assertFalse(clients["claude"]["client_ready"])
        clients = probe(CLAUDE_PLUGIN_ROOT=str(cache), DELIVER_SESSION_ID="fixture")
        self.assertTrue(clients["claude"]["client_ready"])
        engine.chmod(0o600)
        self.assertFalse(probe(True)["claude"]["ok"])
        engine.chmod(0o700)

        # Only one host moved forward. Each stale host should get its own repair.
        result = self.invoke(UPDATE, "update", "--store", self.store, "--target", "codex",
                             "--bundle", self.bundles[1])
        current = json.loads(result.stdout.splitlines()[-1])
        self.assertEqual(current["sequence"], 2)
        self.assertTrue(current["clients"]["codex"]["client_ready"])
        clients = probe(True)
        self.assertTrue(clients["codex"]["ok"])
        for host in ("kimi-code", "antigravity", "claude"):
            self.assertFalse(clients[host]["ok"])
            self.assertEqual(shlex.split(clients[host]["retry"]),
                             ["deliver", "register", "--target", host, "--store", str(self.store)])
        self.assertEqual((self.skill / ".deliver-native").read_text(),
                         str(self.store / "releases/2/codex/skills/deliver"))
        self.assertEqual((self.home / ".kimi-code/skills/deliver/.deliver-native").read_text(),
                         str(release / "kimi/skills/deliver"))

    def test_post_update_rejects_stale_skill_without_rewriting_it(self):
        (self.bin / "git").symlink_to(shutil.which("git"))
        self.install()
        skill = self.skill / "SKILL.md"
        expected = skill.read_bytes()
        skill.write_bytes(b"stale")
        result = self.invoke(UPDATE, "doctor", "--host", "codex", "--store", self.store, fail=True)
        client = json.loads(result.stdout)["clients"]["codex"]
        self.assertFalse(client["ok"])
        self.assertEqual(skill.read_bytes(), b"stale")
        result = self.invoke(UPDATE, *shlex.split(client["retry"])[1:])
        self.assertTrue(json.loads(result.stdout.splitlines()[-1])["ok"])
        self.assertEqual(skill.read_bytes(), expected)

    def test_claude_complete_cache_and_executable_required(self):
        self.install()
        cache = self.home / "cache"
        shutil.copytree(self.store / "releases/1/plugin", cache)
        writable(cache)
        self.claude_cache(cache, stage123.VERSION + "+1")
        engine = cache / "bin/deliver-engine"
        engine.chmod(0o700)
        self.invoke(UPDATE, "register", self.store, "claude")
        engine.chmod(0o600)
        self.invoke(UPDATE, "register", self.store, "claude", fail=True)
        engine.chmod(0o700)
        extra = cache / "agents/foreign.md"
        extra.write_text("extra")
        self.invoke(UPDATE, "register", self.store, "claude", fail=True)
        extra.unlink()
        agent = next((cache / "agents").glob("*.md"))
        agent.chmod(0o600)
        agent.write_text("changed")
        self.invoke(UPDATE, "register", self.store, "claude", fail=True)
        agent.unlink()
        self.invoke(UPDATE, "register", self.store, "claude", fail=True)

    def test_conflicting_codex_registration(self):
        self.install()
        for conflict in ["python3 -I /old/hooks/chat-gate.py codex",
                         "'/another install/bin/deliver-engine' chat-gate codex"]:
            with self.subTest(conflict=conflict):
                group = {"hooks": [{"type": "command", "command": conflict}]}
                data = {"hooks": {"UserPromptSubmit": [group]}}
                self.hooks.write_text(json.dumps(data))
                self.invoke(UPDATE, "register", self.store, "codex", "--chat-approvals", fail=True)
                self.assertEqual(self.hooks.read_text(), json.dumps(data))
                self.hooks.unlink()
                self.invoke(UPDATE, "register", self.store, "codex", "--chat-approvals")
                data = json.loads(self.hooks.read_text())
                data["hooks"]["UserPromptSubmit"].append(group)
                self.hooks.write_text(json.dumps(data))
                self.invoke(UPDATE, "register", self.store, "codex", fail=True)
                self.assertEqual(self.hooks.read_text(), json.dumps(data))

    def test_invalid_codex_command_keeps_settings(self):
        self.install()
        for command in (None, 123, " ", ""):
            with self.subTest(command=command):
                group = {"hooks": [{"type": "command", "command": command}]}
                original = json.dumps({"hooks": {"UserPromptSubmit": [group]}})
                self.hooks.write_text(original)
                self.invoke(UPDATE, "register", self.store, "codex", "--chat-approvals", fail=True)
                self.assertEqual(self.hooks.read_text(), original)

    def test_signed_versions_across_updates(self):
        self.install()
        payload = pack(ENGINE, 2)
        bundle = self.root / "other"
        def signed(claude, agy):
            for name, version in [("plugin/.claude-plugin/plugin.json", claude),
                                  ("antigravity/plugin.json", agy)]:
                info = json.loads(base64.b64decode(payload["files"][name]))
                info["version"] = version
                payload["files"][name] = base64.b64encode(json.dumps(info).encode()).decode()
            bundle.unlink(missing_ok=True)
            seal(payload, self.key, bundle)
        for version in ["2.8.0", "4.0.0", "3.00.1", "3.2", "3.x.1", "3.0.1+2"]:
            signed(version + "+2", version)
            self.invoke(UPDATE, "install", self.store, bundle, fail=True)
        signed("3.0.1+2", "3.0.0")
        self.invoke(UPDATE, "install", self.store, bundle, fail=True)
        signed("3.0.1+2", "3.0.1")
        self.invoke(UPDATE, "install", self.store, bundle)
        self.invoke(UPDATE, "profile", self.store, "patch")
        for seq, version in [(2, "3.0.1+2"), (1, stage123.VERSION + "+1")]:
            self.invoke(UPDATE, "select", self.store, str(seq))
            self.claude_cache(self.store / f"releases/{seq}/plugin", version)
            self.invoke(UPDATE, "register", self.store, "claude")
            market = self.store / "marketplace/.claude-plugin/marketplace.json"
            self.assertEqual(json.loads(market.read_bytes())["plugins"][0]["version"], version)
        result = self.invoke(UPDATE, "launch", self.store, "patch", "claude", "/bin/echo", "--")
        self.assertIn(str(self.store / "releases/2/plugin"), result.stdout)

    def test_update_and_rollback(self):
        self.hooks.parent.mkdir()
        other = {"type": "command", "command": "/other/program chat-gate codex"}
        self.hooks.write_text(json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [other]}]}, "other": 1}))
        self.install(chat=True)
        original = self.hooks.read_bytes()
        self.invoke(UPDATE, "pin", self.store, "active")
        self.install(version=2)
        self.assertEqual(self.hooks.read_bytes(), original)
        for i in (2, 1):
            self.invoke(UPDATE, "select", self.store, str(i))
            self.invoke(UPDATE, "register", self.store, "codex", "--chat-approvals")
            binary = self.store / f"releases/{i}/plugin/bin/deliver-engine"
            self.assertEqual((self.skill / "bin/deliver-engine").resolve(), binary)
            data = json.loads(self.hooks.read_bytes())
            self.assertEqual(data["other"], 1)
            keep, new = data["hooks"]["UserPromptSubmit"]
            self.assertEqual(keep["hooks"], [other])
            self.assertEqual(self.hooks.read_bytes(), original)
            self.assertEqual(shlex.split(new["hooks"][0]["command"]),
                             [str(self.skill / "bin/deliver-engine"), "chat-gate", "codex"])
            report = json.loads(self.invoke(binary, "doctor", "--host", "codex").stdout)
            self.assertEqual(report["codex_hook"]["expected_command"], new["hooks"][0]["command"])
            previous = self.store / f"releases/{3-i}/plugin/bin/deliver-engine"
            stale = json.loads(self.invoke(previous, "doctor", "--host", "codex").stdout)
            self.assertEqual(stale["codex_hook"]["reason"], "command_mismatch")
            self.assertEqual((self.store / "pins/active").resolve(), self.store / "releases/1")

    def test_interrupted_switch_before_skill_mount(self):
        self.install("all", chat=True)
        first = {p: p.read_bytes() for p in (self.hooks, self.kimi)}
        self.install("all", version=2)
        second = {p: p.read_bytes() for p in first}
        self.invoke(UPDATE, "select", self.store, "1")
        self.invoke(UPDATE, "register", self.store, "all")
        # Simulate an interrupted older updater with a release-specific command.
        legacy = json.loads(second[self.hooks])
        legacy["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"] = (
            shlex.quote(str(self.store / "releases/2/plugin/bin/deliver-engine")) + " chat-gate codex")
        second[self.hooks] = json.dumps(legacy).encode()
        for chat in ([], ["--chat-approvals"]):
            with self.subTest(chat=chat):
                self.hooks.write_bytes(second[self.hooks])
                self.invoke(UPDATE, "register", self.store, "codex", *chat)
                self.assertEqual(self.hooks.read_bytes(), first[self.hooks])
        self.kimi.write_bytes(second[self.kimi])
        self.invoke(UPDATE, "register", self.store, "kimi-code")
        self.assertEqual(self.kimi.read_bytes(), first[self.kimi])

        mixed = json.loads(first[self.hooks])
        mixed["hooks"]["UserPromptSubmit"].extend(json.loads(second[self.hooks])["hooks"]["UserPromptSubmit"])
        self.hooks.write_text(json.dumps(mixed))
        self.invoke(UPDATE, "register", self.store, "codex", fail=True)
        self.assertEqual(json.loads(self.hooks.read_bytes()), mixed)

        binary = self.store / "releases/2/plugin/bin/deliver-engine"
        binary.chmod(0o700)
        binary.write_bytes(b"tampered")
        self.hooks.write_bytes(second[self.hooks])
        self.invoke(UPDATE, "register", self.store, "codex", fail=True)
        self.assertEqual(self.hooks.read_bytes(), second[self.hooks])

    def test_replace_old(self):
        self.skill.mkdir(parents=True)
        old = self.root / "source tree"
        for name in ("bin", "lib", "docs", "schemas"):
            (self.skill / name).symlink_to(old / name)
        (self.skill / "SKILL.md").write_text("previous")
        old_hook = "python3 -I " + shlex.quote(str(old / "hooks/chat-gate.py")) + " codex"
        self.hooks.write_text(json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [
            {"type": "command", "command": old_hook}]}]}}))
        self.install()
        self.assertNotIn("python3", self.hooks.read_text())
        self.assertIn("chat-gate codex", self.hooks.read_text())
        self.assertFalse((self.skill / "lib").is_symlink())
        backup, = (self.hooks.parent / ".deliver-backups").glob("*/SKILL.md")
        self.assertEqual(backup.read_text(), "previous")

    def test_no_write_on_conflict(self):
        self.hooks.parent.mkdir()
        self.hooks.write_text('{"hooks": {}, "hooks": {}}')
        self.install(chat=True, fail=True)
        self.assertFalse(self.skill.exists())
        self.assertEqual(self.hooks.read_text(), '{"hooks": {}, "hooks": {}}')
        self.hooks.unlink()
        self.hooks.symlink_to(self.kit)
        self.invoke(UPDATE, "register", self.store, "codex", fail=True)
        self.assertTrue(self.hooks.is_symlink())
        self.hooks.unlink()
        self.skill.mkdir(parents=True)
        (self.skill / "SKILL.md").write_text("private")
        self.invoke(UPDATE, "register", self.store, "codex", fail=True)
        self.assertEqual((self.skill / "SKILL.md").read_text(), "private")
        self.assertFalse(self.hooks.exists())

    def test_stale_selection_or_damaged_release(self):
        self.install()
        args = [UPDATE, "register", self.store, "kimi-code"]
        self.invoke(*args, DELIVER_EXPECTED_RELEASE=str(self.store / "releases/2"), fail=True)
        self.assertFalse(self.kimi.exists())
        binary = self.store / "releases/1/plugin/bin/deliver-engine"
        binary.chmod(0o700)
        binary.write_bytes(b"tampered")
        self.invoke(*args, fail=True)
        self.assertFalse(self.kimi.exists())

    def test_kimi_upgrade_preserves_user_content(self):
        old = self.home / ".kimi/skills/deliver"
        old.mkdir(parents=True)
        for name in ("bin", "lib", "docs", "schemas"):
            (old / name).symlink_to(self.root / "source" / name)
        (old / "SKILL.md").write_text("previous")
        self.install("kimi-code")
        self.assertFalse(old.exists())
        backup, = (self.home / ".kimi/.deliver-backups").glob("*/SKILL.md")
        self.assertEqual(backup.read_text(), "previous")
        self.kimi.write_text(self.kimi.read_text() + 'default_model="retain"\n')
        self.install("kimi-code", version=2)
        text = self.kimi.read_text()
        self.assertIn("releases/2/plugin", text)
        self.assertIn('default_model="retain"', text)
        changed = text.replace("timeout=10}]", "timeout=10}, {event='custom'}]")
        self.kimi.write_text(changed)
        self.invoke(UPDATE, "register", self.store, "kimi-code", fail=True)
        self.assertEqual(self.kimi.read_text(), changed)

    def test_foreign_codex_hook_is_not_an_opt_in(self):
        self.hooks.parent.mkdir()
        original = json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [
            {"type": "command", "command": "/other/releases/2/plugin/bin/deliver-engine chat-gate codex"}]}]}})
        self.hooks.write_text(original)
        self.install()
        self.assertEqual(self.hooks.read_text(), original)

    def test_kimi_settings_conflict(self):
        self.kimi.parent.mkdir()
        self.kimi.write_text("hooks = []\n")
        self.install("kimi-code", fail=True)
        self.assertEqual(self.kimi.read_text(), "hooks = []\n")
        self.assertFalse((self.kimi.parent / "skills/deliver").exists())


if __name__ == "__main__":
    unittest.main()
