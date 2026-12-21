"""Install and upgrade all adapters in a disposable HOME."""
import json
import os
from pathlib import Path
import subprocess

from harness import Sandbox


ROOT = Path(__file__).resolve().parents[2]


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
        subprocess.run(["bash", ROOT / "scripts/install.sh", "--target", "all"],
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
            self.assertIn("green loop", self.cli(host, "steps", "light"))
        native = self.destinations["antigravity"] / "agents/deliver-tester.md"
        self.assertIn("subagent: true", native.read_text())
        self.assertFalse(native.is_symlink())
        native.write_text("obsolete")
        for host in ("codex", "kimi-code", "antigravity"):
            (self.destinations[host] / "docs").unlink()
        self.install()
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
        for key in ("flow_id", "step", "snapshot", "revision", "expected"):
            self.assertEqual(start[key], resumed[key], key)
        self.assert_main_intact()

    def test_claude_layout(self):
        self.check_resume("claude")

    def test_antigravity_layout(self):
        self.check_resume("antigravity")

    def test_codex_layout(self):
        self.check_resume("codex")

    def test_codex_replaces_symlink_and_refreshes_skill(self):
        entry = self.destinations["codex"] / "SKILL.md"
        entry.parent.mkdir(parents=True)
        old = self.root / "previous.md"
        old.write_text("previous checkout")
        entry.symlink_to(old)
        for _ in range(2):
            subprocess.run(["bash", ROOT / "scripts/install.sh", "--target", "codex"],
                           cwd=self.root, stdout=subprocess.PIPE, check=True)
            self.assertFalse(entry.is_symlink())
            self.assertEqual(entry.read_bytes(), (ROOT / "skills/deliver/SKILL.md").read_bytes())
            self.assertEqual(old.read_text(), "previous checkout")
            entry.write_text("installed old version")

    def test_kimi_layout(self):
        self.check_resume("kimi-code")
