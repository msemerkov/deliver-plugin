"""Install and upgrade all adapters in a disposable HOME."""
import json
import os
import shutil
from pathlib import Path
import subprocess

from harness import Sandbox


ROOT = Path(__file__).resolve().parents[2]
INSTALL_28 = "tests/install3/fixtures/frozen-2.8.sh"


class HostInstall(Sandbox):
    def setUp(self):
        super().setUp()
        # Emulate marketplace add/install and force the update fallback on run two.
        stub = self.root / "claude"
        stub.write_text("""#!/usr/bin/env bash
set -eu
echo "$*" >> "$HOME/commands"
case "$*" in
  'plugin marketplace add '*)
    [ ! -f "$HOME/source" ] || exit 1
    echo "$4" > "$HOME/source" ;;
  'plugin marketplace update deliver-local') test -s "$HOME/source" ;;
  'plugin install deliver@deliver-local')
    [ ! -e "$HOME/cache" ] || exit 1
    ln -s "$(cat "$HOME/source")" "$HOME/cache" ;;
  'plugin update deliver@deliver-local') test -e "$HOME/cache" ;;
  *) exit 2 ;;
esac
""")
        stub.chmod(0o755)
        os.environ["PATH"] = str(self.root) + os.pathsep + os.environ["PATH"]
        self.destinations = {
            "claude": self.root / "cache",
            "antigravity": self.root / ".gemini/config/plugins/deliver",
            "codex": self.root / ".codex/skills/deliver",
            "kimi-code": self.root / ".kimi/skills/deliver",
        }

    def install(self):
        subprocess.run(["bash", ROOT / INSTALL_28, "--target", "all"],
                       cwd=self.root, stdout=subprocess.PIPE, check=True)

    def cli(self, host, *args):
        tool = self.destinations[host] / "bin/deliver-engine"
        return json.loads(subprocess.check_output([tool, *args], cwd=self.wt))

    def test_install_and_upgrade(self):
        self.install()
        for host, dest in self.destinations.items():
            skill = dest / "skills/deliver" if host in ("claude", "antigravity") else dest
            for file in (skill / "SKILL.md", dest / "lib/deliver_engine/cli.py",
                         dest / "schemas/flow-state-v2.schema.json", dest / "docs/hosts.md"):
                self.assertTrue(file.is_file(), file)
            for source in (ROOT / "skills/deliver/references").glob("*.md"):
                self.assertEqual((skill / "references" / source.name).read_bytes(), source.read_bytes())
            self.assertTrue((skill / "references/intake.md").is_file())
            self.assertTrue((dest / "docs/legacy-workflow.md").is_file())
            self.assertIn("green loop", self.cli(host, "steps", "light"))
        native = self.destinations["antigravity"] / "agents/deliver-tester.md"
        self.assertIn("subagent: true", native.read_text())
        self.assertFalse(native.is_symlink())
        native.write_text("obsolete")
        for host in ("codex", "kimi-code", "antigravity"):
            (self.destinations[host] / "docs").unlink()
        for host in ("codex", "kimi-code"):
            (self.destinations[host] / "references").unlink()
        self.install()
        for host in ("codex", "kimi-code"):
            self.assertTrue((self.destinations[host] / "references/gates.md").is_file())
        self.assertIn("subagent: true", native.read_text())
        calls = (self.root / "commands").read_text().splitlines()
        self.assertIn("plugin marketplace update deliver-local", calls)
        self.assertIn("plugin update deliver@deliver-local", calls)
        for host, dest in self.destinations.items():
            self.assertEqual((dest / "docs").resolve(), ROOT / "docs")
            self.assertIn("green loop", self.cli(host, "steps", "light"))

    def check_resume(self, host):
        self.install()
        data = self.wt / ".agents/deliver"
        data.mkdir(parents=True)
        (data / "plan.md").write_text("Confirmed fixture")
        config = data / "config.json"
        config.write_text(json.dumps(dict(product=["product"], tests=["tests"], test=["true"])))
        start = self.cli(host, "init", "--host", host, "--base", "main", "--forge", "github",
                         "--route", "light", "--config", config, "--data-class", "fixture")
        self.install()
        resumed = self.cli(host, "resume")
        self.assertEqual(start["step"], "implement")
        self.assertEqual(resumed["host"], host)
        for key in ("flow_id", "step", "snapshot", "revision", "expected", "instructions"):
            self.assertEqual(start[key], resumed[key], key)
        guide = self.cli(host, "--compact", "next")["instructions"]
        self.assertEqual(guide, resumed["instructions"])
        installed = self.destinations[host]
        skill = installed / "skills/deliver" if host in ("claude", "antigravity") else installed
        self.assertTrue(Path(guide["path"]).samefile(skill / "references/work.md"))
        worker = self.cli(host, "--compact", "handoff", "--role", "implementer")
        file = Path(worker["instructions"]["path"])
        self.assertTrue(file.is_file())
        self.assertTrue((installed / "agents" / file.name).is_file())
        self.assertEqual(worker["instructions"]["actions"], [])
        self.assert_main_intact()

    def test_claude_layout(self):
        self.check_resume("claude")

    def test_antigravity_layout(self):
        self.check_resume("antigravity")

    def test_codex_layout(self):
        self.check_resume("codex")

    def test_codex_doctor_copy_lifecycle(self):
        # Change only a disposable engine checkout and a non-default Codex home.
        source = self.root / "source checkout"
        for name in ("bin/deliver-engine", INSTALL_28, "skills/deliver/SKILL.md"):
            (source / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, source / name)
        shutil.copytree(ROOT / "lib/deliver_engine", source / "lib/deliver_engine",
                        ignore=shutil.ignore_patterns("__pycache__"))
        home = self.root / "custom home"
        os.environ["CODEX_HOME"] = str(home)
        self.destinations["codex"] = home / "skills/deliver"
        entry = self.destinations["codex"] / "SKILL.md"
        original = source / "skills/deliver/SKILL.md"

        def install():
            subprocess.check_output(["bash", source / INSTALL_28, "--target", "codex"])

        def check(status, reason):
            before = (entry.read_bytes(), entry.stat().st_mtime_ns)
            report = self.cli("codex", "--compact", "doctor")
            self.assertEqual(report["checks"]["codex_install"], status == "match")
            detail = report["codex_skill"]
            self.assertEqual((detail["status"], detail["reason"]), (status, reason))
            self.assertEqual((entry.read_bytes(), entry.stat().st_mtime_ns), before)
            self.assertNotIn("private note", json.dumps(report))
            return detail

        install()
        check("match", "identical")
        original.write_bytes(original.read_bytes() + b"\nUpdated instructions\n")
        stale = check("mismatch", "content_changed")
        self.assertIn("bash scripts/install.sh --target codex", stale["hint"])
        install()
        check("match", "identical")
        entry.write_text("private note")
        check("mismatch", "content_changed")
        original.unlink()
        self.assertNotIn("install.sh", check("unavailable", "source_unavailable")["hint"])
        self.assertFalse((self.root / ".codex").exists())
        self.assert_main_intact()

    def test_codex_doctor_requires_matching_engine_and_regular_copy(self):
        self.install()
        dest = self.destinations["codex"]
        entry = dest / "SKILL.md"
        entry.unlink()
        self.assertEqual(self.cli("codex", "doctor")["codex_skill"]["reason"], "installed_missing")
        entry.mkdir()
        self.assertEqual(self.cli("codex", "doctor")["codex_skill"]["reason"], "installed_unavailable")
        entry.rmdir()
        entry.symlink_to(ROOT / "skills/deliver/SKILL.md")
        self.assertEqual(self.cli("codex", "doctor")["codex_skill"]["reason"], "installed_symlink")
        self.assertTrue(entry.is_symlink())
        self.install()
        (dest / "bin").unlink()
        missing = json.loads(subprocess.check_output([ROOT / "bin/deliver-engine", "doctor"], cwd=self.wt))
        self.assertEqual(missing["codex_skill"]["reason"], "engine_unavailable")
        (dest / "bin").mkdir()
        tool = dest / "bin/deliver-engine"
        shutil.copy2(ROOT / "bin/deliver-engine", tool)
        report = self.cli("codex", "doctor")
        self.assertFalse(report["checks"]["codex_install"])
        self.assertEqual(report["codex_skill"]["reason"], "engine_mismatch")
        self.assertEqual(report["codex_skill"]["status"], "unavailable")

    def test_codex_replaces_symlink_and_refreshes_skill(self):
        entry = self.destinations["codex"] / "SKILL.md"
        entry.parent.mkdir(parents=True)
        old = self.root / "previous.md"
        old.write_text("previous checkout")
        entry.symlink_to(old)
        for _ in range(2):
            subprocess.run(["bash", ROOT / INSTALL_28, "--target", "codex"],
                           cwd=self.root, stdout=subprocess.PIPE, check=True)
            self.assertFalse(entry.is_symlink())
            self.assertEqual(entry.read_bytes(), (ROOT / "skills/deliver/SKILL.md").read_bytes())
            self.assertEqual(old.read_text(), "previous checkout")
            entry.write_text("installed old version")

    def test_kimi_layout(self):
        self.check_resume("kimi-code")

    def test_write_boundary(self):
        """Installed layouts, with no external client sandbox or model call."""
        self.install()
        for host, dest in self.destinations.items():
            with self.subTest(host=host):
                work = self.main / ".agents/worktrees" / ("worker-" + host)
                self.git("worktree", "add", "-b", "worker-" + host, str(work), cwd=self.main)
                data = work / ".agents/deliver"
                data.mkdir(parents=True)
                (data / "plan.md").write_text("confirmed")
                config = data / "config.json"
                cfg = dict(product=["product"], tests=["test.py"], test=["true"])
                tool = dest / "bin/deliver-engine"
                args = [tool, "init", "--host", host, "--base", "main", "--route", "light", "--data-class", "fixture",
                        "--config", config]
                config.write_text(json.dumps(dict(cfg, main_checkout="isolated")))
                refused = subprocess.run(args, cwd=work, text=True, capture_output=True)
                self.assertEqual(refused.returncode, 1)
                error = json.loads(refused.stderr)
                self.assertEqual(error["reason"], "main_checkout_isolation_unavailable")
                self.assertIn("strict", error["diagnostic"]["hint"])
                self.assertFalse((data / "state.json").exists())
                config.write_text(json.dumps(cfg))
                os.environ["DELIVER_SESSION_ID"] = host
                subprocess.run(args, cwd=work, check=True, stdout=subprocess.DEVNULL)
                target = self.main / "product"
                before = (data / "state.json").read_bytes()
                if host == "claude":
                    for action in ("Edit", "Write", "NotebookEdit"):
                        field = "notebook_path" if action == "NotebookEdit" else "file_path"
                        payload = dict(cwd=str(work), session_id=host, tool_name=action,
                                       tool_input={field: str(target)})
                        result = subprocess.run(["bash", dest / "hooks/guard-main-checkout.sh"],
                                                input=json.dumps(payload), cwd=work,
                                                text=True, capture_output=True, check=True)
                        self.assertEqual(json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")
                subprocess.run(["/bin/sh", "-c", 'printf %s "$1" > "$2"', "fixture", host, target],
                               cwd=work, check=True)
                self.assertEqual(target.read_text(), host)
                check = subprocess.run([tool, "git-check"], cwd=work, capture_output=True, text=True)
                self.assertEqual(check.returncode, 1)
                self.assertEqual(json.loads(check.stderr)["reason"], "main_checkout_changed:product")
                self.assertEqual((data / "state.json").read_bytes(), before)
