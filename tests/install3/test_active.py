"""Re-register signed native releases while a pinned light flow waits on Gate B and CI.

Only local bare Git, scripted PTY answers and the #97 fake GitHub CLI are used.
No model session, user profile or network remote is involved.
"""
import hashlib
import json
import os
from pathlib import Path
import pty
import select
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "evals/reliability/readiness97"
PORT = ROOT / "evals/portability"
sys.path.insert(0, str(PORT))
from test_update123 import bootstrap, keypair, pack, seal, writable


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Active(unittest.TestCase):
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
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.main = self.root / "main"
        self.wt = self.root / "worktree"
        self.remote = self.root / "origin.git"
        self.env = dict(HOME=str(self.root), PATH="/usr/bin:/bin", GIT_ALLOW_PROTOCOL="file",
                        GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", GIT_AUTHOR_NAME="Test",
                        GIT_COMMITTER_NAME="Test", GIT_AUTHOR_EMAIL="test@example.org",
                        GIT_COMMITTER_EMAIL="test@example.org")
        self.git("init", "--bare", "-b", "main", self.remote, cwd=self.root)
        self.git("init", "-b", "main", self.main, cwd=self.root)
        self.git("remote", "add", "origin", self.remote, cwd=self.main)
        (self.main / ".gitignore").write_text(".agents/\n")
        (self.main / "product").write_text("initial")
        self.git("add", ".", cwd=self.main)
        self.git("commit", "-m", "base", cwd=self.main)
        self.git("push", "origin", "main", cwd=self.main)
        self.git("worktree", "add", "-b", "feature/demo", self.wt, cwd=self.main)
        (self.main / "product").write_text("unsaved user edits")
        self.data = self.wt / ".agents/deliver"
        self.data.mkdir(parents=True)
        (self.data / "plan.md").write_text("confirmed")
        self.sid = "primary"
        self.home = self.root / "store"
        self.addCleanup(writable, self.home)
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

    def git(self, *args, cwd):
        return subprocess.check_output(["/usr/bin/git", *args], cwd=cwd, env=self.env,
                                       stderr=subprocess.PIPE, text=True, timeout=30).strip()

    def assert_main_intact(self):
        files = {path.name: path.read_bytes() for path in self.main.iterdir() if path.name != ".git"}
        self.assertEqual(files, {".gitignore": b".agents/\n", "product": b"unsaved user edits"})

    def manage(self, action, *args):
        return Path(subprocess.check_output([self.updater, action, self.home, *args],
                    cwd=self.root, env=dict(HOME=str(self.root), PATH="/nonexistent"),
                    text=True, timeout=30).strip())

    def call(self, *args, error=None):
        p = subprocess.run([self.engine, *args], cwd=self.wt, env=self.env,
                           capture_output=True, timeout=30)
        self.assertEqual(p.returncode, int(error is not None), p)
        self.assertFalse(p.stdout if error else p.stderr, p)
        result = json.loads(p.stderr if error else p.stdout)
        if error:
            self.assertEqual(result["reason"], error)
        return result

    def gate(self, *, terminal_only=True, notifications, host="codex"):
        config = self.data / "config.json"
        config.write_text(json.dumps(dict(
            product=["product"], tests=["test.txt"], test=[str(self.suite)],
            expected_failure="broken", required_checks=["lint"], terminal_only=terminal_only,
            notifications=notifications, message="local light", labels=["gate-change", "team one"],
            regression=dict(format="junit", id="target", path="test.txt", targeted=True))))
        state = self.call("init", "--host", host, "--base", "main", "--forge", "github",
                          "--route", "light", "--order", "tests-first", "--config", config)
        for action in ["red", "implement", "green", "review"]:
            self.assertEqual(state["step"], action)
            if action in ("red", "implement"):
                (self.wt / ("test.txt" if action == "red" else "product")).write_text("fixed")
            if action == "review":
                role = "deliver-correctness-reviewer"
                report = self.wt / state["reports"][role]
                report.parent.mkdir(parents=True, exist_ok=True)
                report.write_text(json.dumps(dict(state["report_fields"], reviewer=role,
                                                   verdict="NO_OBJECTIONS", issues=[])))
            state = self.call("event", action, "--flow", state["flow_id"], "--rev",
                              str(state["revision"]), "--id", action)
        self.assertEqual(state["step"], "gate_b")

    def read(self):
        state = json.loads(self.state.read_bytes())
        expected = state.pop("checksum")
        raw = json.dumps(state, sort_keys=True, separators=(",", ":")).encode()
        self.assertEqual(expected, hashlib.sha256(raw).hexdigest())
        self.assertEqual(state["session_id"], self.sid)
        rows = state["journal"]
        self.assertEqual([row["revision"] for row in rows], list(range(state["revision"] + 1)))
        self.assertEqual(len({row["event_id"] for row in rows}), len(rows))
        return state

    def operator(self, kind, *, silence=False, foreign=False):
        # Only the local bare remote and the disposable fixture use these answers.
        state = self.read()
        args = ["event", kind, "--id", state["step"] + "-" + kind, "--rev", str(state["revision"]),
                "--flow", state["flow_id"]]
        self.call(*args, error="operator_terminal_required")
        fields = [state[k] for k in ("flow_id", "revision", "step", "host", "session_id",
                                     "snapshot", "spec_hash", "contract_hash", "diff_base", "config")]
        raw = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()
        token = hashlib.sha256(raw).hexdigest()[:6].upper()
        answer = f"{kind} {token}".encode()
        master, slave = pty.openpty()
        try:
            with subprocess.Popen([self.engine, *args], env=self.env, cwd=self.wt,
                                  stdin=slave, stderr=slave, stdout=subprocess.PIPE) as proc:
                try:
                    deadline = time.monotonic() + 15
                    prompt = b""
                    while answer not in prompt.splitlines():
                        self.assertIsNone(proc.poll(), prompt)
                        self.assertLess(time.monotonic(), deadline, prompt)
                        if select.select([master], [], [], 0.1)[0]:
                            prompt += os.read(master, 2048)
                    if silence:
                        self.assertEqual(self.read(), state)
                    reply = answer + b"\n"
                    if foreign:
                        fields[4] = "unrelated-session"
                        raw = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()
                        other = hashlib.sha256(raw).hexdigest()[:6].upper()
                        self.assertNotEqual(token, other)
                        reply = f"{kind} {other}\n".encode()
                    os.write(master, b"\x04" if silence else reply)
                    out = proc.communicate(timeout=40)[0]
                    self.assertEqual(proc.returncode, int(silence or foreign), out[:60])
                    if silence or foreign:
                        error = b""
                        while b"confirmation_mismatch" not in error and select.select([master], [], [], 1)[0]:
                            error += os.read(master, 2048)
                        self.assertIn(b"confirmation_mismatch", error)
                        self.assertEqual(self.read(), state)
                finally:
                    if proc.poll() is None:
                        proc.kill()
        finally:
            os.close(slave)
            os.close(master)

    def install(self, seq):
        args = ["/bin/sh", ROOT / "scripts/install.sh", "--updater", self.updater,
                "--updater-sha256", digest(self.updater), "--store", self.home,
                "--target", "codex", "--chat-approvals", "--bundle", self.media[seq]]
        if seq == 1:
            args.extend(["--kit", self.kit, "--kit-sha256", digest(self.kit)])
        subprocess.run(args, cwd=self.root, env={"HOME": str(self.root), "PATH": "/nonexistent"},
                       stdout=subprocess.PIPE, check=True, timeout=30)

    def deliver(self, *args, missing_git=False):
        env = dict(HOME=str(self.root), CODEX_HOME=str(self.root / "terminal-only"),
                   PATH="/nonexistent" if missing_git else "/usr/bin:/bin")
        result = subprocess.run([self.updater, *args, "--target", "codex", "--store", self.home],
                                cwd=self.wt, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, int(missing_git), result.stderr)
        report = json.loads(result.stdout.splitlines()[-1])
        self.assertEqual(report["clients"]["codex"]["client_ready"], not missing_git)
        return report

    def change(self, seq, label, cli):
        before = self.state.read_bytes()
        hooks = self.profile / ".codex/hooks.json"
        pinned = hooks.read_bytes()
        codex = self.root / ".codex"
        if cli:
            args = ["rollback", "--sequence", "1"] if seq == 1 else ["update", "--bundle", self.media[seq]]
            # Independent terminal-only registration. The pinned session retains its own chat hook.
            codex = self.root / "terminal-only"
            if seq == 4:
                # Selection succeeds while CI is running, but doctor cannot find git.
                # Repair just the registration. Do not retry the release or publication.
                failed = self.deliver(*args, missing_git=True)
                self.assertEqual(failed["sequence"], seq)
                self.assertFalse(failed["ok"])
                self.assertEqual(self.state.read_bytes(), before)
                self.assertEqual(hooks.read_bytes(), pinned)
                args = ["register"]
            self.assertEqual(self.deliver(*args)["sequence"], seq)
            self.assertFalse((codex / "hooks.json").exists())
        elif seq == 1:
            self.manage("select", "1")
            self.manage("register", "codex", "--chat-approvals")
        else:
            self.install(seq)
        current = self.home / "releases" / str(seq)
        self.assertEqual(self.manage("verify"), current)
        self.assertEqual(self.manage("pin", label), current)
        self.assertEqual((codex / "skills/deliver/bin/deliver-engine").resolve(),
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
        hook = doctor(link, DELIVER_CODEX_CLI=str(self.root / "missing"))["codex_hook"]
        self.assertEqual(hook["status"], "unknown")
        self.assertEqual(hook["reason"], "cli_missing")
        self.assertEqual(hook["source"], str(hooks))
        self.assertEqual(shlex.split(hook["expected_command"]), [str(link.resolve()), "chat-gate", "codex"])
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
        self.exercise_active(cli=False)

    def test_active_update_rollback_cli(self):
        self.assertEqual(self.deliver("register")["sequence"], 2)
        self.exercise_active(cli=True)

    def exercise_active(self, cli):
        self.gate(notifications=False)
        gate = self.state.read_bytes()
        for seq in (3, 1):
            self.change(seq, f"gate-{seq}", cli)
            self.assertEqual(self.call("resume")["step"], "gate_b")
            self.assertEqual(self.state.read_bytes(), gate)
        self.assertFalse((self.tools / "writes").exists())
        revision = self.read()["revision"]
        self.operator("approve")
        self.assertEqual(self.read()["revision"], revision + 1)
        approved = self.read()["approvals"]["gate_b"]
        self.operator("published")
        self.assertEqual(self.read()["revision"], revision + 2)
        self.assertEqual(self.call("resume")["step"], "ci")
        pending = self.read()
        self.assertEqual(pending["revision"], revision + 3)
        self.assertEqual(pending["ci_status"], "running")
        self.assertEqual(pending["mr_id"], "42")
        self.assertEqual(pending["pushed_sha"], self.git("rev-parse", "feature/demo", cwd=self.remote))
        for seq in (4, 1):
            self.change(seq, f"ci-{seq}", cli)
            pending = self.resume_ci(pending, approved, "ci")
        (self.tools / "passed").touch()
        done = self.resume_ci(pending, approved, "done")
        self.assertEqual(done["ci_status"], "success")
        final = self.state.read_bytes()
        self.assertEqual(self.call("resume")["step"], "done")
        self.assertEqual(self.state.read_bytes(), final)
        self.check_publication(done, approved)
        self.assert_main_intact()

    def resume_ci(self, previous, approved, expected):
        self.assertEqual(self.call("resume")["step"], expected)
        state = self.read()
        self.assertEqual(state["revision"], previous["revision"] + 1)
        self.assertEqual(state["journal"][-1]["type"], "ci")
        self.assertEqual(state["journal"][-1]["event_id"], f"resume-ci-{previous['revision']}")
        self.check_publication(previous, approved)
        return state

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
