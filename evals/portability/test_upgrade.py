"""Offline cross-directory regressions. Use the build Python as a private runtime."""
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import build


class Upgrade(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        home = self.home = Path(work.name).resolve()
        self.old = home / "old version"
        self.new = home / "new version"
        source = subprocess.check_output(["git", "archive", build.REF, ".claude-plugin", "bin", "hooks",
                                         "lib", "scripts", "agents", "adapters", "skills", "schemas", "docs"],
                                         cwd=build.HERE.parents[1])
        build.unpack(io.BytesIO(source), self.old)
        build.adapt(self.old)
        (self.old / "runtime/bin").mkdir(parents=True)
        (self.old / "runtime/bin/python3.13").symlink_to(sys.executable)
        shutil.copytree(self.old, self.new, symlinks=True)
        (self.old / "skills/deliver/SKILL.md").write_text("previous version")
        self.tools = home / "tools"
        self.tools.mkdir()
        for name in "git jq bash sed date stat cat basename dirname ln cp mv mktemp mkdir rm".split():
            (self.tools / name).symlink_to(shutil.which(name))
        self.env = dict(HOME=str(home), PATH=str(self.tools))
        self.skill = home / ".codex/skills/deliver"
        self.config = home / ".codex/hooks.json"
        self.config.parent.mkdir()
        self.config.write_text('{"keep":123}')

    def install(self, root, target, *args, ok=True):
        result = subprocess.run(["bash", root / "scripts/install.sh", "--target", target, *args],
                                env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, ok, result.stderr + result.stdout)
        return result

    def test_guard_dependencies(self):
        for name in "sed stat basename dirname date".split():
            with self.subTest(name=name):
                tool = self.tools / name
                tool.rename(self.home / name)
                cmd = ["bash", self.new / "hooks/guard-main-checkout.sh"]
                result = subprocess.run(cmd, input='{"session_id":"x","tool_input":{"file_path":"product"}}',
                                        env=self.env, capture_output=True, text=True)
                (self.home / name).rename(tool)
                self.assertEqual(result.returncode, 2)
                self.assertIn(name, result.stderr)

    def test_claude_stale_success_rejected(self):
        cli = self.tools / "claude"
        cli.write_text("""#!/bin/bash
if [[ $2 == list ]]; then
  echo '[{"id":"deliver@deliver-local","enabled":true,"version":"2.7.0"}]'
fi
""")
        cli.chmod(0o755)
        result = self.install(self.new, "claude", ok=False)
        self.assertNotIn("[claude] OK", result.stdout)

    def test_interrupted_antigravity(self):
        self.install(self.old, "antigravity")
        dest = self.home / ".gemini/config/plugins/deliver"
        tool = self.tools / "ln"
        real = tool.resolve()
        tool.unlink()
        tool.write_text(f'#!/bin/bash\n"{real}" "$@"\nexit 73\n')
        tool.chmod(0o755)
        self.install(self.new, "antigravity", ok=False)
        for link in ("plugin.json", "skills", "agents", "bin", "lib", "schemas", "docs"):
            self.assertTrue((dest / link).resolve(strict=True).is_relative_to(self.old), link)

    def test_codex_transfer_both_directions(self):
        original = self.config.read_bytes()
        for bundle in (self.old, self.new, self.new, self.old):
            self.install(bundle, "codex", "--chat-approvals")
            self.assertEqual((self.skill / "SKILL.md").read_bytes(), (bundle / "skills/deliver/SKILL.md").read_bytes())
            self.assertTrue((self.skill / "bin").samefile(bundle / "bin"))
            self.assertEqual(self.config.with_suffix(".json.before-deliver").read_bytes(), original)
            data = json.loads(self.config.read_text())
            self.assertEqual(data["keep"], 123)
            group, = data["hooks"]["UserPromptSubmit"]
            hook, = group["hooks"]
            self.assertIn(str(bundle), hook["command"])

    def test_codex_conflicts(self):
        self.install(self.old, "codex", "--chat-approvals")
        before = self.config.read_bytes()
        skill = self.skill / "SKILL.md"
        skill.write_text("local edits")
        self.install(self.new, "codex", "--chat-approvals", ok=False)
        self.assertEqual(self.config.read_bytes(), before)
        self.assertEqual(skill.read_text(), "local edits")
        skill.write_text("previous version")
        edited = before.replace(b"chat-gate.py", b"chat-gate.py --custom")
        self.config.write_bytes(edited)
        self.install(self.new, "codex", "--chat-approvals", ok=False)
        self.assertEqual(self.config.read_bytes(), edited)
        self.assertTrue((self.skill / "bin").samefile(self.old / "bin"))

    def test_existing_opt_in_survives_without_new_flag(self):
        self.install(self.old, "codex", "--chat-approvals")
        self.install(self.new, "codex")
        self.assertIn(str(self.new), self.config.read_text())
        self.assertNotIn(str(self.old), self.config.read_text())

    def test_install_does_not_opt_in(self):
        original = self.config.read_bytes()
        self.install(self.old, "codex")
        self.install(self.new, "codex")
        self.assertEqual(self.config.read_bytes(), original)

    def test_failed_registration_restores_previous_skill(self):
        self.install(self.old, "codex")
        original = self.config.read_bytes()
        self.config.with_suffix(".json.before-deliver").symlink_to(self.home / "missing")
        self.install(self.new, "codex", "--chat-approvals", ok=False)
        self.assertEqual(self.config.read_bytes(), original)
        self.assertEqual((self.skill / "SKILL.md").read_text(), "previous version")
        self.assertTrue((self.skill / "bin").samefile(self.old / "bin"))

    def test_inner_guard_failure_blocks(self):
        check = self.new / "bin/check-main-checkout.sh"
        check.write_text("exit 73\n")
        result = subprocess.run(["bash", self.new / "hooks/guard-main-checkout.sh"], env=self.env,
                                input='{"session_id":"x","tool_input":{"file_path":"product"}}',
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)

    def test_kimi_both_locations(self):
        for bundle in (self.old, self.new, self.old):
            self.install(bundle, "kimi-code")
            for name in (".kimi-code", ".kimi"):
                dest = self.home / name / "skills/deliver"
                self.assertTrue((dest / "SKILL.md").samefile(bundle / "skills/deliver/SKILL.md"))
                self.assertTrue((dest / "bin").samefile(bundle / "bin"))

    def test_kimi_local_file_stops_both_updates(self):
        self.install(self.old, "kimi")
        entry = self.home / ".kimi-code/skills/deliver/SKILL.md"
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.unlink(missing_ok=True)
        entry.write_text("custom")
        self.install(self.new, "kimi", ok=False)
        self.assertEqual(entry.read_text(), "custom")
        self.assertTrue((self.home / ".kimi/skills/deliver/bin").samefile(self.old / "bin"))

    def test_manifest_without_bash(self):
        (self.tools / "bash").unlink()
        hooks = json.loads((self.new / "hooks/hooks.json").read_text())["hooks"]
        for event in ("PreToolUse", "SubagentStop"):
            with self.subTest(event=event):
                cmd = hooks[event][0]["hooks"][0]["command"]
                result = subprocess.run(["/bin/sh", "-c", cmd], input="{}", capture_output=True,
                                        text=True, env=dict(self.env, CLAUDE_PLUGIN_ROOT=str(self.new)))
                self.assertEqual(result.returncode, 2)
                self.assertIn("bash", result.stderr.lower())

    def test_trust_distinct_from_registration(self):
        self.install(self.new, "codex", "--chat-approvals")
        cli = self.home / "fake-codex"
        cli.write_text(f"""#!{sys.executable}
import sys, json, os
from pathlib import Path
for line in sys.stdin:
    msg = json.loads(line)
    path = Path.home()/'.codex/hooks.json'
    command = json.loads(path.read_text())['hooks']['UserPromptSubmit'][0]['hooks'][0]['command']
    status = os.environ['STATUS']
    hook = dict(enabled=status!='disabled', command=command, sourcePath=str(path),
                eventName='userPromptSubmit', trustStatus='trusted' if status=='disabled' else status)
    if status=='wrong':
        hook.update(command='other', trustStatus='trusted')
    result = dict(data=[dict(cwd=os.getcwd(), hooks=[hook], errors=[])])
    print(json.dumps(dict(id=msg['id'], result=result)),flush=True)
""")
        cli.chmod(0o755)
        before = self.config.read_bytes()
        for status in ("unknown", "untrusted", "modified", "trusted", "disabled", "wrong"):
            with self.subTest(status=status):
                env = dict(self.env, STATUS=status)
                if status != "unknown":
                    env["DELIVER_CODEX_CLI"] = str(cli)
                out = subprocess.check_output([self.skill / "bin/deliver-engine", "doctor"],
                                              cwd=self.home, env=env)
                data = json.loads(out)
                self.assertTrue(data["checks"]["codex_hook_registered"])
                self.assertEqual(data["codex_hook"]["status"], "unknown" if status=="wrong" else status)
                self.assertEqual(data["checks"]["codex_hook_trusted"], status=="trusted")
        self.assertEqual(self.config.read_bytes(), before)
        self.assertFalse((self.config.parent / "config.toml").exists())

    def test_missing_cli_and_opt_out_never_report_trust(self):
        for opt_in, expected in ((False, "not_registered"), (True, "unknown")):
            self.install(self.new, "codex", *(["--chat-approvals"] if opt_in else []))
            data = json.loads(subprocess.check_output(
                [self.skill / "bin/deliver-engine", "doctor"], cwd=self.home,
                env=dict(self.env, DELIVER_CODEX_CLI=str(self.home / "absent"))))
            self.assertEqual(data["codex_hook"]["status"], expected)
            self.assertFalse(data["checks"]["codex_hook_trusted"])
            self.assertFalse(data["ok"])

    def stop(self, message, active=False, role="deliver:deliver-code-reviewer"):
        hooks = json.loads((self.new / "hooks/hooks.json").read_text())["hooks"]
        command = hooks["SubagentStop"][0]["hooks"][0]["command"]
        event = dict(agent_type=role, cwd=str(self.home), last_assistant_message=message,
                     stop_hook_active=active, hook_event_name="SubagentStop")
        return subprocess.run(["/bin/sh", "-c", command], input=json.dumps(event), text=True,
                              capture_output=True, env=dict(self.env, CLAUDE_PLUGIN_ROOT=str(self.new)))

    def test_stop_rechecks_and_limits_invalid_results(self):
        path = self.home / ".agents/deliver/reports/test.json"
        path.parent.mkdir(parents=True)
        for value in (None, "bad", '{"verdict":"OBJECTIONS","issues":[]}'):
            if value is not None:
                path.write_text(value)
            for message in ("no report", f"report_path: {path}"):
                with self.subTest(value=value, message=message):
                    self.assertEqual(self.stop(message).returncode, 2)
                    retried = self.stop(message, True)
                    self.assertEqual(retried.returncode, 0)
                    self.assertFalse(json.loads(retried.stdout)["continue"])
        path.write_text('{"verdict":"NO_OBJECTIONS","issues":[]}')
        for active in (True, False):
            result = self.stop(f"report_path: {path}", active)
            self.assertEqual((result.returncode, result.stdout), (0, ""))
        path.write_text("invalid again")
        self.assertFalse(json.loads(self.stop(f"report_path: {path}", True).stdout)["continue"])
        self.assertEqual(self.stop("no report", True, "other").stdout, "")

    def test_stop_dependency_failure_is_bounded(self):
        for name in ("bash", "git", "jq", "dirname", "cat"):
            with self.subTest(name=name):
                tool = self.tools / name
                tool.rename(self.home / name)
                try:
                    self.assertEqual(self.stop("no report").returncode, 2)
                    result = self.stop("no report", True)
                    self.assertEqual(result.returncode, 0)
                    self.assertFalse(json.loads(result.stdout)["continue"])
                finally:
                    (self.home / name).rename(tool)

    def test_stop_missing_runtime_does_not_loop(self):
        (self.new / "runtime/bin/python3.13").unlink()
        for active in (False, True):
            result = self.stop("no report", active)
            self.assertEqual(result.returncode, 0)
            self.assertFalse(json.loads(result.stdout)["continue"])
