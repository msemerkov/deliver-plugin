"""Re-register signed native releases while a pinned light flow waits on Gate B and CI.

Only local bare Git, scripted PTY answers and the #97 fake GitHub CLI are used.
No model session, user profile or network remote is involved.
"""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "evals/reliability/readiness97"
PORT = ROOT / "evals/portability"
sys.path.insert(0, str(FIXTURES))
import codex97
from test_update123 import bootstrap, keypair, pack, seal, writable


class Active(codex97.Trial):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        cls.updater = base / "deliver-update"
        engine = base / "deliver-engine"
        shutil.copy2(os.environ.get("DELIVER_TEST_ENGINE", ROOT / "engine-rs/target/release/deliver-engine"), engine)
        shutil.copy2(os.environ.get("DELIVER_TEST_UPDATER", ROOT / "updater-rs/target/release/deliver-update"), cls.updater)
        cls.suite = base / "suite"
        if "PROBE123" in os.environ:
            shutil.copy2(os.environ["PROBE123"], cls.suite)
        else:
            subprocess.run(["rustc", "--edition", "2021", PORT / "probe123.rs", "-o", cls.suite], check=True)

        release, recovery = base / "key", base / "rescue"
        keypair(release)
        keypair(recovery)
        cls.kit = base / "kit"
        cls.kit.write_bytes(bootstrap(cls.updater, release.with_suffix(".der"), recovery.with_suffix(".der"), 1))
        cls.media = {}
        for seq in (1, 2, 3, 4):
            cls.media[seq] = base / f"release-{seq}"
            seal(pack(engine, seq), release, cls.media[seq])

    def setUp(self):
        super().setUp()
        self.home = self.root / "store"
        self.addCleanup(writable, self.home)
        self.prefix = []
        self.order = "tests-first"
        self.terminal = True
        self.state = self.data / "state.json"
        self.tools = self.root / "tools"
        self.tools.mkdir()
        gh = self.tools / "gh"
        gh.write_text("#!" + sys.executable + " -I\n" + (FIXTURES / "forge97.py").read_text())
        gh.chmod(0o700)
        git = self.tools / "git"
        git.write_text("""#!/bin/sh
case "$1" in
    push|commit) echo "$1" >> "${0%/*}/writes" ;;
esac
exec /usr/bin/git "$@"
""")
        git.chmod(0o700)
        self.install(1)
        self.install(2)
        self.profile = self.manage("profile", "active")
        self.engine = self.profile / "plugin/bin/deliver-engine"
        self.env.update(HOME=str(self.profile), CODEX_HOME=str(self.profile / ".codex"),
                        CODEX_THREAD_ID=self.sid, DELIVER_NOTIFY_DRY_RUN="1",
                        PATH=str(self.tools) + ":/usr/bin:/bin")

    def install(self, seq):
        args = ["/bin/sh", ROOT / "scripts/install.sh", "--updater", self.updater,
                "--updater-sha256", codex97.digest(self.updater), "--store", self.home,
                "--target", "codex", "--chat-approvals", "--bundle", self.media[seq]]
        if seq == 1:
            args.extend(["--kit", self.kit, "--kit-sha256", codex97.digest(self.kit)])
        subprocess.run(args, cwd=self.root, env={"HOME": str(self.root), "PATH": "/nonexistent"},
                       stdout=subprocess.PIPE, check=True, timeout=30)

    def change(self, seq, label):
        before = self.state.read_bytes()
        hooks = self.profile / ".codex/hooks.json"
        pinned = hooks.read_bytes()
        if seq == 1:
            self.manage("select", "1")
            self.manage("register", "codex", "--chat-approvals")
        else:
            self.install(seq)
        current = self.home / "releases" / str(seq)
        self.assertEqual(self.manage("verify"), current)
        self.assertEqual(self.manage("pin", label), current)
        self.assertEqual((self.root / ".codex/skills/deliver/bin/deliver-engine").resolve(),
                         current / "plugin/bin/deliver-engine")
        self.assertEqual(self.manage("resume-profile", "active"), self.profile)
        self.assertEqual(self.engine.resolve(), self.home / "releases/2/plugin/bin/deliver-engine")
        self.assertEqual(hooks.read_bytes(), pinned)
        command = json.loads(pinned)["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
        self.assertEqual(shlex.split(command), [str(self.engine.resolve()), "chat-gate", "codex"])
        self.assertEqual(self.state.read_bytes(), before)

    def test_registered_entrypoints(self):
        codex = self.root / ".codex"
        self.env.update(HOME=str(self.root), CODEX_HOME=str(codex))
        self.engine = codex / "skills/deliver/bin/deliver-engine"
        self.gate(terminal_only=False, notifications=False)
        linked = self.call("next")
        self.engine = self.engine.resolve()
        direct = self.call("next")
        self.assertEqual(direct["reason"], "awaiting_chat_decision")
        self.assertEqual(linked["reason"], direct["reason"])
        self.assertEqual(linked["chat_binding"], direct["chat_binding"])
        self.assertEqual(linked["instructions"], direct["instructions"])
        self.assertTrue(Path(linked["instructions"]["path"]).is_file())

    def test_host_diagnostics(self):
        release = self.manage("verify")
        env = dict(HOME=str(self.root), PATH="/usr/bin:/bin", GIT_CONFIG_NOSYSTEM="1")

        def doctor(engine, *args, **extra):
            return json.loads(subprocess.check_output([engine, "doctor", *args],
                              cwd=self.root, env=dict(env, **extra), timeout=20))

        codex = self.root / ".codex"
        hooks = codex / "hooks.json"
        link = codex / "skills/deliver/bin/deliver-engine"
        self.assertEqual(doctor(link)["codex_hook"]["status"], "unknown")
        hooks.unlink()
        self.assertTrue(doctor(link)["client_ready"])
        for value in (None, 42, "  "):
            with self.subTest(command=value):
                group = {"hooks": [{"type": "command", "command": value}]}
                hooks.write_text(json.dumps({"hooks": {"UserPromptSubmit": [group]}}))
                self.assertFalse(doctor(link)["client_ready"])
        hooks.write_text('{"hooks":{"UserPromptSubmit":[{"hooks":[{"type":"command",'
                         '"command":"/old/bin/deliver-engine chat-gate codex"}]}]}}')
        self.assertFalse(doctor(link)["client_ready"])
        for target, path in [("kimi-code", ".kimi-code/skills/deliver"),
                             ("antigravity", ".gemini/config/plugins/deliver")]:
            subprocess.run([self.updater, "register", self.home, target], env=env,
                           cwd=self.root, check=True, stdout=subprocess.PIPE)
            entry = self.root / path / "bin/deliver-engine"
            for result in (doctor(entry), doctor(entry.resolve(), "--host", target)):
                self.assertTrue(result["client_ready"], result)
                self.assertNotIn("codex_hook", result)
        (self.root / ".kimi-code/config.toml").write_text("hooks=[]")
        self.assertFalse(doctor(entry.resolve(), "--host", "kimi-code")["client_ready"])
        (self.root / ".gemini/config/plugins/deliver/plugin.json").unlink()
        self.assertFalse(doctor(entry)["client_ready"])

        cache = self.root / "claude cache"
        shutil.copytree(release / "plugin", cache)
        self.addCleanup(writable, cache)
        claude = dict(CLAUDE_PLUGIN_ROOT=str(cache), DELIVER_SESSION_ID="fixture")
        for root in (cache, release / "plugin"):
            self.assertTrue(doctor(root / "bin/deliver-engine", **claude)["client_ready"])
        engine = cache / "bin/deliver-engine"
        original = release / "plugin/bin/deliver-engine"
        engine.chmod(0o600)
        self.assertFalse(doctor(original, **claude)["client_ready"])
        engine.chmod(0o500)
        agents = cache / "agents"
        agents.chmod(0o700)
        agent = next(agents.glob("*.md"))
        agent.unlink()
        for entry in (engine, original):
            self.assertFalse(doctor(entry, **claude)["client_ready"])
        shutil.copy2(release / "plugin/agents" / agent.name, agent)
        extra = agents / "foreign.md"
        extra.write_text("extra")
        self.assertFalse(doctor(engine, **claude)["client_ready"])
        extra.unlink()
        self.assertTrue(doctor(engine, **claude)["client_ready"])
        skill = cache / "skills/deliver/SKILL.md"
        skill.chmod(0o600)
        skill.write_text("changed")
        self.assertFalse(doctor(cache / "bin/deliver-engine", **claude)["client_ready"])

    def test_active_update_rollback(self):
        self.gate(notifications=False)
        gate = self.state.read_bytes()
        for seq in (3, 1):
            self.change(seq, f"gate-{seq}")
            self.assertEqual(self.call("resume")["step"], "gate_b")
            self.assertEqual(self.state.read_bytes(), gate)
        self.assertFalse((self.tools / "writes").exists())
        self.operator("approve")
        approved = self.read()["approvals"]["gate_b"]
        self.operator("published")
        self.assertEqual(self.call("resume")["step"], "ci")
        pending = self.read()
        self.assertEqual(pending["ci_status"], "running")
        self.assertEqual(pending["mr_id"], "42")
        self.assertEqual(pending["pushed_sha"], self.git("rev-parse", "feature/demo", cwd=self.remote))
        for seq in (4, 1):
            self.change(seq, f"ci-{seq}")
            self.assertEqual(self.call("resume")["step"], "ci")
            self.check_publication(pending, approved)
        (self.tools / "passed").touch()
        for _ in range(2):
            self.assertEqual(self.call("resume")["step"], "done")
            self.assertEqual(self.read()["ci_status"], "success")
            self.check_publication(pending, approved)
        self.assert_main_intact()

    def check_publication(self, pending, approved):
        state = self.read()
        self.assertEqual(state["approvals"]["gate_b"], approved)
        for key in ("flow_id", "mr_id", "pushed_sha", "gates"):
            self.assertEqual(state[key], pending[key])
        journal = state["journal"]
        self.assertEqual(journal[:len(pending["journal"])], pending["journal"])
        self.assertEqual(journal[-1]["evidence"]["run_ids"], [19])
        self.assertEqual(sum(r["type"] == "approve" for r in journal), 1)
        self.assertEqual(sum(r["type"] == "published" for r in journal), 1)
        self.assertEqual((self.tools / "writes").read_text().splitlines(), ["commit", "push", "request"])


if __name__ == "__main__":
    unittest.main()
