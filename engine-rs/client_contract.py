"""Claude client adapters in disposable linked worktrees with only Git on PATH."""

import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from context_contract import ROOT, RUST, Sandbox

LEGACY = {
    "session-env": "hooks/session-env.sh",
    "guard-main-checkout": "hooks/guard-main-checkout.sh",
    "statusline": "scripts/statusline.sh",
    "check-main-checkout": "bin/check-main-checkout.sh",
}


class Clients(Sandbox):
    def setUp(self):
        super().setUp()
        self.tools = self.root / "tools"
        self.tools.mkdir()
        (self.tools / "git").symlink_to(shutil.which("git"))
        self.progress = self.wt / ".agents/deliver/progress.json"
        self.progress.parent.mkdir(parents=True)
        self.doc = dict(
            session_id="test",
            child_session_ids=["child"],
            flow="deliver demo",
            steps=["start", "your review", "finish"],
            current=2,
            note="проверка",
        )
        self.save()
        self.event = dict(
            session_id="test",
            cwd=str(self.main),
            tool_name="Write",
            tool_input=dict(file_path="product"),
        )

    def save(self):
        self.progress.write_text(json.dumps(self.doc))

    def call(self, op, data=None, *args, legacy=False, **env):
        cmd = ["/bin/bash", ROOT / LEGACY[op]] if legacy else [RUST, op]
        return subprocess.run(
            [*cmd, *args],
            input=data if isinstance(data, str) else json.dumps(data),
            env=dict(os.environ, **({"PATH": str(self.tools)} if not legacy else {}), **env),
            cwd=self.main,
            text=True,
            capture_output=True,
            timeout=12,
        )

    def pair(self, op, data=None, *args, **env):
        def run(legacy):
            p = self.call(op, data, *args, legacy=legacy, **env)
            self.assertEqual(p.stderr, "")
            return p.returncode, json.loads(
                p.stdout
            ) if op == "guard-main-checkout" and p.stdout else p.stdout

        expected = run(True)
        actual = run(False)
        self.assertEqual(actual, expected)
        return actual

    def test_guard(self):
        for sid in ("test", "child", "other"):
            for name in (
                "product",
                "new dir/a.ipynb",
                str(self.wt / "product"),
                ".git/index",
                ".agents/worktrees/other/x",
                ".claude/worktrees/b/x",
            ):
                data = dict(self.event, session_id=sid, tool_input=dict(notebook_path=name))
                _, deny = self.pair("guard-main-checkout", data)
                code, reason = self.pair("check-main-checkout", None, name, sid, str(self.main))
                self.assertEqual(code, 2 if deny else 0)
                if deny:
                    self.assertEqual(
                        deny["hookSpecificOutput"]["permissionDecisionReason"], reason.strip()
                    )
        self.assert_main_intact()

    def test_session(self):
        path = self.root / "env file"
        for sid in ["abc.A_1-2", "not safe", "$(echo bad)", "", "привет"]:
            for legacy in (True, False):
                path.write_text("before\n")
                p = self.call(
                    "session-env", dict(session_id=sid), legacy=legacy, CLAUDE_ENV_FILE=str(path)
                )
                self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "", ""))
                if legacy:
                    expected = path.read_bytes()
                else:
                    self.assertEqual(path.read_bytes(), expected)
        path.unlink()
        path.symlink_to(self.main / "product")
        self.assertNotEqual(
            self.call("session-env", self.event, CLAUDE_ENV_FILE=str(path)).returncode, 0
        )
        self.assert_main_intact()

    def test_status(self):
        for current in (0, 1, 2, 3):
            self.doc["current"] = current
            self.save()
            for cwd in (self.wt, self.main, self.root):
                self.pair(
                    "statusline",
                    dict(workspace=dict(current_dir=str(cwd)), model=dict(display_name="Model")),
                )
        self.pair("statusline", "not json")

    def test_outside_repository(self):
        target = self.root / "other" / "new"
        self.assertEqual(self.pair("check-main-checkout", None, target, "test"), (0, ""))

    def test_inactive(self):
        for state in ("old", "done", "other"):
            self.doc.update(done=state == "done", session_id="x" if state == "other" else "test")
            self.save()
            if state == "old":
                os.utime(self.progress, (1, 1))
            self.assertEqual(self.pair("guard-main-checkout", self.event), (0, ""))
            self.pair("statusline", self.event)

    def test_selection(self):
        local = self.main / ".agents/deliver/progress.json"
        local.parent.mkdir(parents=True)
        local.write_text(json.dumps(dict(self.doc, flow="local")))
        now = int(time.time())
        os.utime(local, (now - 120, now - 120))
        self.assertIn("local", self.pair("statusline", self.event)[1])
        self.assertTrue(self.pair("guard-main-checkout", self.event)[1])
        os.utime(self.progress, (now - 180, now - 180))
        self.assertFalse(self.pair("guard-main-checkout", self.event)[1])
        self.assertEqual(
            len(
                self.pair("statusline", self.event, DELIVER_FLOW_MAX_AGE_SECONDS="60")[
                    1
                ].splitlines()
            ),
            1,
        )

    def test_linked_target(self):
        (self.wt / "alias").symlink_to(self.main)
        (self.wt / "file").symlink_to(self.main / "product")
        (self.main / "outgoing").symlink_to(self.wt / "product")
        for path in [
            self.main / "outgoing",
            self.wt / "file",
            self.wt / "alias/missing/file",
            self.main / ".agents/worktrees/../../file",
        ]:
            event = dict(self.event, tool_input=dict(file_path=str(path)))
            p = self.call("pre-tool-use", event)
            self.assertEqual(
                json.loads(p.stdout)["hookSpecificOutput"]["permissionDecision"], "deny"
            )

    def test_fail_closed(self):
        for event in ("broken", {}, dict(self.event, session_id="")):
            self.assertEqual(self.call("pre-tool-use", event).returncode, 2)
        (self.tools / "git").unlink()
        self.assertEqual(self.call("guard-main-checkout", self.event).returncode, 2)
        (self.tools / "git").symlink_to(shutil.which("git"))
        self.progress.write_text("{")
        self.assertEqual(self.call("guard-main-checkout", self.event).returncode, 2)
        self.assertEqual(len(self.call("statusline", self.event).stdout.splitlines()), 1)
        self.progress.unlink()
        self.progress.symlink_to(self.main / "product")
        self.assertEqual(self.call("guard-main-checkout", self.event).returncode, 2)

    def test_status_escapes(self):
        self.doc["note"] = "hello\x1b[2J\nsecret"
        self.save()
        p = self.call("statusline", dict(self.event, model=dict(display_name="bad\x1b[2J")))
        self.assertNotIn("\x1b[2J", p.stdout)
        self.assertEqual(len(p.stdout.splitlines()), 2)


class NativeDoctor(Sandbox):
    def setUp(self):
        super().setUp()
        self.plugin = self.root / "plugin root"
        self.binary = self.plugin / "bin/deliver-engine"
        self.binary.parent.mkdir(parents=True)
        shutil.copy2(RUST, self.binary)
        self.home = self.root / ".codex"
        install = self.home / "skills/deliver"
        for folder in [install, self.plugin / "skills/deliver"]:
            folder.mkdir(parents=True)
            (folder / "SKILL.md").write_text("test")
        (install / "bin").symlink_to(self.binary.parent)
        self.cmd = shlex.quote(str(self.binary))
        self.config = self.home / "hooks.json"
        self.tools = self.root / "tools"
        self.tools.mkdir()
        (self.tools / "git").symlink_to(shutil.which("git"))
        self.cli = self.root / "codex"
        self.cli.write_text(
            "#!"
            + sys.executable
            + """ -I
import json,os,sys
assert sys.argv[1:]==["app-server"]
for i,method in enumerate(["initialize","hooks/list"]):
    item=json.loads(sys.stdin.readline())
    assert item["method"]==method
    status=os.environ["STATUS"]
    hook=dict(eventName="userPromptSubmit",command=os.environ["CMD"],sourcePath=os.environ["SOURCE"],enabled=status!="disabled",trustStatus=status)
    if status in ("command","sourcePath","eventName"):
        hook.update(trustStatus="trusted")
        hook[status]="not-matching"
    hooks=[hook]
    if status=="duplicate":
        hook["trustStatus"]="trusted"
        hooks.append(hook)
    if status=="parallel":
        hook["trustStatus"]="trusted"
        hooks.append(dict(hook,command="python3 -I /old/hooks/chat-gate.py codex",sourcePath="/other"))
    if status=="limit":
        print("x"*(4*1024*1024+1),flush=True)
        break
    entry=dict(cwd=os.getcwd(),hooks=hooks,errors=[])
    if status=="scope":
        hook["trustStatus"]="trusted"
        entry["cwd"]="/different"
    print(json.dumps({"method":"notice","params":{"secret":"private"}}))
    print(json.dumps(dict(id=i,result={} if i==0 else dict(data=[entry]))),flush=True)
"""
        )
        self.cli.chmod(0o700)
        self.env = dict(
            os.environ,
            PATH=str(self.tools),
            CODEX_HOME=str(self.home),
            CMD=self.cmd + " chat-gate codex",
            SOURCE=str(self.config),
        )
        self.config.write_text(
            json.dumps(
                dict(
                    hooks=dict(
                        UserPromptSubmit=[
                            dict(hooks=[dict(type="command", command=self.env["CMD"])])
                        ]
                    )
                )
            )
        )

    def doctor(self, **kwargs):
        p = subprocess.run(
            [self.binary, "doctor", "--native"],
            cwd=self.main,
            env=dict(self.env, **kwargs),
            capture_output=True,
            timeout=12,
        )
        self.assertEqual((p.returncode, p.stderr), (0, b""))
        self.assertNotIn(b"private", p.stdout)
        data = json.loads(p.stdout)
        for k in ["python3", "bash", "jq"]:
            self.assertNotIn(k, data["checks"])
        self.assertEqual(data["runtime"], "rust")
        self.assertTrue(data["local_tools"])
        return data

    def test_codex(self):
        before = self.config.read_bytes()
        self.assertEqual(self.doctor()["codex_hook"]["status"], "unknown")
        for status in (
            "trusted",
            "untrusted",
            "modified",
            "disabled",
            "command",
            "sourcePath",
            "eventName",
            "scope",
            "duplicate",
            "parallel",
            "limit",
        ):
            with self.subTest(status=status):
                report = self.doctor(STATUS=status, DELIVER_CODEX_CLI=str(self.cli))
                expected = (
                    status
                    if status in ("trusted", "untrusted", "modified", "disabled")
                    else "unknown"
                )
                self.assertEqual(report["codex_hook"]["status"], expected)
                self.assertEqual(report["client_ready"], status == "trusted")
                self.assertFalse(report["publication_ready"])
        self.assertEqual(self.config.read_bytes(), before)
        self.config.unlink()
        self.assertEqual(self.doctor()["codex_hook"]["status"], "not_registered")

    def test_mixed_codex_installations(self):
        env = dict(STATUS="trusted", DELIVER_CODEX_CLI=str(self.cli))
        baseline = json.loads(self.config.read_text())
        for extra, ready in (("python3 -I '/old plugin/hooks/chat-gate.py' codex", False),
                             ("'old/bin/deliver-engine' chat-gate codex", False),
                             ("python3 /unrelated/hook.py", True)):
            with self.subTest(extra=extra):
                baseline["hooks"]["UserPromptSubmit"] = baseline["hooks"]["UserPromptSubmit"][:1]
                baseline["hooks"]["UserPromptSubmit"].append(
                    dict(hooks=[dict(type="command", command=extra)]))
                self.config.write_text(json.dumps(baseline))
                self.assertEqual(self.doctor(**env)["client_ready"], ready)

    def test_claude(self):
        manifest = json.loads((ROOT / "hooks/hooks.json").read_text())
        folder = self.plugin / "hooks"
        folder.mkdir()
        path = folder / "hooks.json"
        env = dict(CLAUDE_PLUGIN_ROOT=str(self.plugin), DELIVER_SESSION_ID="session")
        path.write_text(json.dumps(manifest))
        self.assertFalse(self.doctor(**env)["client_ready"])
        for event, cmd in dict(
            UserPromptSubmit="chat-gate claude",
            PreToolUse="guard-main-checkout",
            SessionStart="session-env",
            SubagentStop="subagent-stop",
        ).items():
            manifest["hooks"][event][0]["hooks"][0]["command"] = self.cmd + " " + cmd
        path.write_text(json.dumps(manifest))
        self.assertTrue(self.doctor(**env)["client_ready"])
        hooks = manifest["hooks"]["UserPromptSubmit"][0]["hooks"]
        for extra in (dict(hooks[0]), dict(type="command", command="python3 -I /old/hooks/chat-gate.py claude")):
            hooks.append(extra)
            path.write_text(json.dumps(manifest))
            self.assertFalse(self.doctor(**env)["client_ready"])
            hooks.pop()
        manifest["hooks"]["PreToolUse"][0]["matcher"] = "Edit"
        path.write_text(json.dumps(manifest))
        self.assertFalse(self.doctor(**env)["client_ready"])

    def test_publication(self):
        env = dict(STATUS="trusted", DELIVER_CODEX_CLI=str(self.cli))
        self.git("remote", "set-url", "origin", "git@github.com:private/test.git")
        gh = self.tools / "gh"
        gh.write_text('#!/bin/sh\necho private\ntest "$*" = "auth status"\n')
        gh.chmod(0o700)
        self.assertTrue(self.doctor(**env)["ok"])
        self.git("remote", "set-url", "--push", "origin", "git@github.com:other/test.git")
        self.assertFalse(self.doctor(**env)["publication_ready"])


if __name__ == "__main__":
    unittest.main()
