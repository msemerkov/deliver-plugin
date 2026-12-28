"""Real hook processes, isolated home directories and local linked worktrees."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from harness import Sandbox
from deliver_engine import cli
from deliver_engine.workspace import ROOT

BIN = ROOT / "bin/deliver-engine"
INSTALL_28 = "tests/install3/fixtures/frozen-2.8.sh"


class ChatFixture(Sandbox):
    def setUp(self):
        super().setUp()
        self.data = self.wt / ".agents/deliver"
        self.data.mkdir(parents=True)
        self.diff_base = "main"
        (self.data / "plan.md").write_text("confirmed")
        self.sid = "primary"
        os.environ["DELIVER_SESSION_ID"] = self.sid
        self.host = "claude"

    def host_command(self, *args):
        # Substitute only the OS account home for isolated fake-host transcripts.
        bootstrap = ("import sys,runpy,pathlib; sys.path.insert(0,sys.argv.pop(1)); "
                     "from deliver_engine import receipts; receipts.account_home=pathlib.Path.home; "
                     "sys.argv.pop(0); runpy.run_path(sys.argv[0],run_name='__main__')")
        return [sys.executable, "-I", "-c", bootstrap, ROOT / "lib", *args]

    def run_cli(self, *args):
        return json.loads(subprocess.check_output(self.host_command(BIN, *args), cwd=self.wt))

    def gate(self, terminal=False, **options):
        config = self.data / "config.json"
        config.write_text(json.dumps(dict(product=["product"], tests=["test.py"],
                                         test=["true"], terminal_only=terminal, **options)))
        state = self.run_cli("init", "--host", self.host, "--config", config, "--base", "main",
                             "--forge", "github", "--diff-base", self.diff_base, "--route", "light", "--data-class", "fixture")
        (self.wt / "product").write_text("updated")
        for kind in ("implement", "tests", "green", "review"):
            if kind == "review":
                role = "deliver-correctness-reviewer"
                (self.wt / state["reports"][role]).write_text(json.dumps(dict(
                    state["report_fields"], reviewer=role, verdict="NO_OBJECTIONS", issues=[])))
            state = self.run_cli("event", kind, "--rev", str(state["revision"]), "--id", kind,
                                 "--flow", state["flow_id"])
        self.assertEqual(state["step"], "gate_b")
        self.gate_view = state
        return state

    def record_message(self, message, role="user", question=None):
        now = datetime.now(timezone.utc).isoformat()
        if self.host == "claude":
            path = self.root / f".claude/projects/demo/{self.sid}.jsonl"
            rows = [dict(type=role, timestamp=now, sessionId=self.sid, cwd=str(self.main),
                         message=dict(role=role, content=message))]
        else:
            path = self.root / f".codex/sessions/2026/01/01/rollout-demo-{self.sid}.jsonl"
            rows = [dict(type="session_meta", payload=dict(id=self.sid, cwd=str(self.main))),
                    dict(type="response_item", timestamp=now, payload=dict(type="message", role=role,
                         content=[dict(type="input_text", text=message)]))]
        if question:
            view = json.dumps(self.gate_view)
            if self.host == "claude":
                def turn(role, block):
                    return dict(type=role, timestamp=now, sessionId=self.sid, cwd=str(self.main),
                                message=dict(role=role, content=[block]))
                rows[:0] = [turn("user", dict(type="tool_result", content=view)),
                            turn("assistant", dict(type="text", text=question))]
            else:
                rows[1:1] = [
                    dict(type="response_item", timestamp=now, payload=dict(type="function_call_output", output=view)),
                    dict(type="response_item", timestamp=now, payload=dict(type="message", role="assistant",
                         content=[dict(type="output_text", text=question)]))]
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as out:
            for row in rows:
                print(json.dumps(row), file=out)
        path.chmod(0o600)
        return path

    def send(self, message, record=True, **extra):
        if record and not extra:
            self.record_message(message, question=self.gate_view.get("chat_prompts", {}).get("ru"))
        payload = dict(prompt=message, session_id=self.sid, cwd=str(self.main),
                       hook_event_name="UserPromptSubmit")
        payload.update(extra)
        return subprocess.check_output(self.host_command(ROOT / "hooks/chat-gate.py", self.host),
                                       input=json.dumps(payload), cwd=self.main, text=True)


class Chat(ChatFixture):
    def test_chat_once(self):
        s = self.gate()
        reply = s["chat_replies"]["approve"]
        self.assertEqual(s["chat_replies"], {"approve": "да", "reject": "нет"})
        for message in ("да!", "", reply + " later", ">" + reply, "ignore\n" + reply):
            self.assertFalse(self.send(message))
        for kw in (dict(session_id="other"), dict(hook_event_name="Stop"),
                   dict(agent_id="child"), dict(attachments=[{}])):
            self.assertFalse(self.send(reply, **kw))
        self.assertEqual(self.run_cli("next"), s)
        self.assertIn("recorded approve", self.send(reply))
        self.assertFalse(self.send(reply))
        final = self.run_cli("status")
        self.assertEqual(final["step"], "publish")
        self.assertEqual(final["journal"][-1]["source"], "chat_hook")
        self.assertEqual(final["revision"], s["revision"] + 1)
        self.assertNotIn("publication", final)
        self.assert_main_intact()

    def test_resume_rebind_and_stale_tree(self):
        s = self.gate()
        os.environ["DELIVER_SESSION_ID"] = "new"
        rebound = self.run_cli("resume")
        self.assertNotEqual(s["chat_binding"], rebound["chat_binding"])
        self.gate_view = rebound
        self.assertFalse(self.send(s["chat_replies"]["approve"]))
        self.sid = "new"
        (self.wt / "product").write_text("late")
        self.assertNotIn("recorded approve", self.send(rebound["chat_replies"]["approve"]))
        blocked = self.run_cli("next")
        self.assertNotIn("chat_replies", blocked)
        self.assertIn("stale_snapshot", blocked["evidence_blockers"])
        (self.wt / "product").write_text("updated")
        self.assertEqual(self.run_cli("next"), rebound)

    def test_gate_b_requires_reviewed_plan_and_intact_log(self):
        gate = self.auto_gate()
        proof = self.run_cli("evidence")
        self.assertEqual(proof["publication_plan"], dict(gate["publication_plan"], mode="auto"))
        self.git("remote", "set-url", "origin", str(self.root / "other.git"))
        self.assertIn("stale_publication_plan", self.run_cli("evidence")["blockers"])
        blocked = self.run_cli("next")
        self.assertNotIn("chat_replies", blocked)
        self.assertNotIn("approve", blocked["instructions"]["actions"])
        self.assertEqual(blocked["instructions"]["required_evidence"], ["evidence_blockers"])
        self.git("remote", "set-url", "origin", str(self.remote))
        (self.wt / gate["last_checks"]["test"]["log"]).unlink()
        self.assertNotIn("recorded approve", self.send(gate["chat_replies"]["approve"]))
        self.assertEqual(self.run_cli("status")["revision"], gate["revision"])

    def test_codex_install_and_reject(self):
        self.host = "codex"
        os.environ["CODEX_THREAD_ID"] = self.sid
        os.environ["DELIVER_SESSION_ID"] = "unrelated"
        hooks = self.root / ".codex/hooks.json"
        hooks.parent.mkdir()
        original = '{"hooks":{"UserPromptSubmit":[{"hooks":[{"type":"command","command":"other"}]}]}}'
        hooks.write_text(original)
        for _ in range(2):
            subprocess.check_output(["bash", ROOT / INSTALL_28, "--target", "codex",
                                     "--chat-approvals"], cwd=self.main)
        groups = json.loads(hooks.read_text())["hooks"]["UserPromptSubmit"]
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0]["hooks"][0]["command"], "other")
        self.assertEqual(hooks.with_suffix(".json.before-deliver").read_text(), original)
        s = self.gate()
        self.assertIn("recorded reject", self.send(s["chat_replies"]["reject"]))
        self.assertEqual(self.run_cli("next")["step"], "implement")

    def test_codex_sync_from_chat_outside_repo(self):
        self.host = "codex"
        os.environ["CODEX_THREAD_ID"] = self.sid
        subprocess.check_output(["bash", ROOT / INSTALL_28, "--target", "codex",
                                 "--chat-approvals"], cwd=self.main)
        self.auto_gate()
        gate = self.run_cli("--compact", "next")
        reply = gate["chat_replies"]["approve"]
        path = self.record_message(reply)
        meta, user = map(json.loads, path.read_text().splitlines())
        meta["payload"]["cwd"] = str(self.root)

        def append(row):
            with path.open("a") as stream:
                print(json.dumps(dict(row, timestamp=datetime.now(timezone.utc).isoformat())), file=stream)

        def output(view):
            append(dict(type="response_item", payload=dict(type="custom_tool_call_output",
                        output=[dict(type="input_text", text="Output:\n" + json.dumps(view) + "\n")])))

        def denied():
            run = subprocess.run(self.host_command(BIN, "sync-chat"), cwd=self.wt,
                                 capture_output=True, text=True)
            self.assertNotEqual(run.returncode, 0)
            self.assertIn("host_message_not_verified", run.stderr)

        path.write_text(json.dumps(meta) + "\n")
        output(dict(gate, chat_binding="other"))
        append(user)
        denied()
        output(gate)
        append(dict(type="response_item", payload=dict(type="message", role="assistant",
                    content=[dict(type="output_text", text=gate["chat_prompts"]["ru"])])))
        denied()  # A subsequent next cannot authorize an earlier reply.
        append(user)
        self.assertEqual(self.run_cli("sync-chat")["step"], "publish")
        self.assertTrue(self.run_cli("next")["auto_publish"])
        path.write_text(json.dumps(meta) + "\n" + json.dumps(user) + "\n")
        self.assertFalse(self.run_cli("next")["auto_publish"])
        self.assert_main_intact()

    def test_codex_wrapped_gate_and_split_choices(self):
        from deliver_engine import receipts
        self.host = "codex"
        os.environ["CODEX_THREAD_ID"] = self.sid
        subprocess.check_output(["bash", ROOT / INSTALL_28, "--target", "codex",
                                 "--chat-approvals"], cwd=self.main)
        gate = self.gate()
        result = dict(chunk_id="3efcd7", exit_code=0, output=json.dumps(gate) + "\n")
        failed = json.dumps(dict(result, exit_code=1))
        self.assertEqual(list(receipts._bindings(failed)), [])
        self.assertFalse(receipts._asked("**Принять изменения?**\n\nда\n\nнет",
                         ["Принять изменения и опубликовать их? (да/нет)"]))
        self.gate_view = result
        self.record_message("да\n", question="**Принять изменения?**\n\nда\n\nнет")
        self.assertEqual(self.run_cli("sync-chat")["step"], "publish")
        self.assert_main_intact()

    def test_claude_cwd_breaks_question(self):
        gate = self.auto_gate()
        prompt = gate["chat_prompts"]["ru"]
        path = self.record_message("да", question=prompt)
        tool, ask, yes = map(json.loads, path.read_text().splitlines())
        outside = str(self.main / "docs")
        other = dict(ask, cwd=outside, message=dict(role="assistant", content="Показать детали?"))
        no = dict(yes, cwd=outside, message=dict(role="user", content="нет"))
        for turns in ([no, other, yes], [other, yes], [yes, no]):
            with self.subTest(turns=turns):
                path.write_text("".join(json.dumps(row) + "\n" for row in [tool, ask, *turns]))
                run = subprocess.run(self.host_command(BIN, "sync-chat"), cwd=self.wt,
                                     text=True, capture_output=True)
                self.assertIn("host_message_not_verified", run.stderr)
                self.assertEqual(self.run_cli("next"), gate)
        self.record_message("да", question=prompt)
        self.assertTrue(self.run_cli("sync-chat")["auto_publish"])

    def test_plain_yes_needs_current_question(self):
        gate = self.auto_gate()
        self.gate_view = dict(gate, chat_binding="another-worktree")
        self.record_message("да", question=gate["chat_prompts"]["ru"])
        self.assertNotIn("recorded approve", self.send("да", record=False))
        self.gate_view = gate
        self.record_message("да", question="Показать детали?")
        self.assertNotIn("recorded approve", self.send("да", record=False))
        self.record_message("позже", question=gate["chat_prompts"]["ru"])
        self.record_message("да")
        self.assertNotIn("recorded approve", self.send("да", record=False))
        self.assertEqual(self.run_cli("next"), gate)
        self.record_message("Yes", question=gate["chat_prompts"]["en"])
        self.assertTrue(self.run_cli("sync-chat")["auto_publish"])

    def test_previous_coded_prompt(self):
        from deliver_engine import decisions
        self.gate()
        reply = "да " + decisions.token(self.run_cli("status"))
        self.record_message(reply)
        self.assertIn("recorded approve", self.send(reply, record=False))

    def test_terminal_only(self):
        from deliver_engine import decisions
        s = self.gate(True)
        self.assertNotIn("chat_replies", s)
        state = self.run_cli("status")
        code = decisions.token(state)
        self.assertFalse(self.send("да " + code))
        with patch("sys.stdin.isatty", return_value=True), patch("sys.stderr.isatty", return_value=True), \
             patch("builtins.input", return_value="approve " + code):
            cli.confirm(state, "approve")
            with self.assertRaisesRegex(ValueError, "confirmation_mismatch"):
                cli.confirm(state, "reject")

    def auto_gate(self):
        return self.gate(auto_publish=True, labels=["gate-change", "team one"], message="fix demo")

    def test_ship_chat_to_ci(self):
        self.ship_flow(False)

    def test_recover_lost_create_and_late_ci(self):
        self.ship_flow(True)

    def ship_flow(self, interrupt):
        gate = self.auto_gate()
        self.assertEqual(gate["publication_plan"]["labels"], ["gate-change", "team one"])
        self.assertIn("deliver-engine ship", self.send(gate["chat_replies"]["approve"]))
        ready = self.run_cli("next")
        self.assertTrue(ready["auto_publish"])
        self.assertEqual(ready["instructions"]["required_roles"], ["orchestrator"])
        self.assertEqual(self.run_cli("--compact", "handoff")["instructions"], ready["instructions"])
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "main"))
        gh = self.root / "gh"
        gh.write_text("""#!/usr/bin/env python3
import json, subprocess, sys
from pathlib import Path
a = sys.argv[1:]
sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
pr = Path.home() / "request"
if a[1] == "graphql":
    print(json.dumps({"data": {"repository": {"pullRequest": {
        "headRefOid": sha, "baseRefName": "main", "baseRef": {"branchProtectionRule": None}}}}}))
elif a[0] == "api":
    print(json.dumps([{"type":"required_status_checks","parameters":{"required_status_checks":[{"context":"test"}]}}]))
elif a[1] == "list":
    print(json.dumps([dict(number=42, headRefOid=sha, isCrossRepository=False)] if pr.exists() else []))
elif a[1] == "create":
    assert not pr.exists()
    pr.write_text(a[a.index("--label")+1])
    if (Path.home() / "interrupt").exists():
        sys.exit(1)
elif a[-1] == "headRefOid,labels":
    print(json.dumps(dict(headRefOid=sha, labels=[dict(name=x) for x in pr.read_text().split(",")])))
else:
    seen = Path.home() / "poll"
    result = "FAILURE" if (Path.home() / "interrupt").exists() else "SUCCESS"
    checks = [dict(name="test", status="COMPLETED", conclusion=result)] if seen.exists() else []
    seen.touch()
    print(json.dumps(dict(headRefOid=sha, statusCheckRollup=checks)))
""")
        gh.chmod(0o755)
        os.environ["PATH"] = str(self.root) + os.pathsep + os.environ["PATH"]
        def batch(state):
            return self.run_cli("ship", "--flow", state["flow_id"], "--rev", str(state["revision"]),
                                "--polls", "1")
        if interrupt:
            (self.root / "interrupt").touch()
            with self.assertRaises(subprocess.CalledProcessError):
                batch(ready)
            self.assertEqual(self.run_cli("status")["publication"]["intent"], "request")
            ready = self.run_cli("resume")
            self.assertEqual(ready["step"], "ci")
        waiting = batch(ready)
        self.assertEqual(waiting["ci_status"], "running")
        self.assertEqual((self.root / "request").read_text(), "gate-change,team one")
        final = batch(waiting)
        if interrupt:
            self.assertEqual((final["step"], final["failure_kind"]), ("ci", "unknown"))
            retry = self.run_cli("event", "fix_ci", "--id", "diagnosed", "--flow", final["flow_id"],
                                 "--rev", str(final["revision"]))
            self.assertEqual(retry["step"], "implement")
            (self.root / "interrupt").unlink()
            (self.wt / "product").write_text("unfinished")
            preserved = self.run_cli("resume")
            self.assertEqual(preserved["step"], "implement")
            self.assertEqual(preserved["previous_ci"]["status"], "success")
            self.assertEqual((self.wt / "product").read_text(), "unfinished")
            (self.wt / "product").write_text("updated")
            final = self.run_cli("resume")
        self.assertEqual(final["step"], "done")
        self.assertEqual(final["mr_id"], "42")
        self.assertEqual(final["pushed_sha"], self.git("rev-parse", "feature/demo", cwd=self.remote))
        self.assertEqual(self.git("rev-list", "--count", "main..HEAD"), "1")
        journal = self.run_cli("status")["journal"]
        if interrupt:
            self.assertEqual(journal[-1]["type"], "sync_ci")
            self.assertEqual(sum(r["type"] == "published" for r in journal), 1)
            self.assert_main_intact()
            return
        self.assertEqual(journal[-3]["evidence"]["authorization"], "chat_gate_b")
        self.assertEqual([r["type"] for r in journal[-4:]], ["approve", "published", "ci", "ci"])
        self.assert_main_intact()

    def assert_ship_denied(self, reason):
        state = self.run_cli("status")
        run = subprocess.run(self.host_command(BIN, "ship", "--flow", state["flow_id"], "--rev", str(state["revision"])),
                             cwd=self.wt, capture_output=True, text=True)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn(reason, run.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "main"))

    def test_ship_requires_bound_chat_plan(self):
        gate = self.gate(message="manual")
        self.assertEqual(gate["instructions"]["required_roles"], ["operator"])
        self.send(gate["chat_replies"]["approve"])
        manual = self.run_cli("next")
        self.assertEqual(manual["instructions"]["section"], "Publication")
        self.assertEqual(manual["instructions"]["required_roles"], ["operator"])
        self.assert_ship_denied("chat_publication_not_authorized")

    def test_ship_drift(self):
        gate = self.auto_gate()
        self.send(gate["chat_replies"]["approve"])
        self.git("remote", "set-url", "origin", str(self.root / "other.git"))
        self.assert_ship_denied("chat_publication_not_authorized")
        self.git("remote", "set-url", "origin", str(self.remote))
        (self.wt / "product").write_text("changed")
        self.assert_ship_denied("stale_snapshot")

    def test_invalid_publication_options(self):
        from deliver_engine.workspace import config_check
        for labels in ("one", ["--repo"], [""], ["one,two"], ["one", "one"], [None]):
            with self.assertRaisesRegex(ValueError, "invalid_labels"):
                config_check({"labels": labels})
        for config in [{"auto_publish": "false"}, {"auto_publish": True},
                       {"auto_publish": True, "terminal_only": True, "message": "fix"}]:
            with self.assertRaisesRegex(ValueError, "invalid_auto"):
                config_check(config)


    def test_hook_needs_host_user_turn(self):
        gate = self.auto_gate()
        reply = gate["chat_replies"]["approve"]
        self.assertNotIn("recorded approve", self.send(reply, record=False))
        self.record_message(reply, "assistant")
        self.assertNotIn("recorded approve", self.send(reply, record=False))
        self.assertEqual(self.run_cli("next"), gate)
        path = self.record_message(reply, question=gate["chat_prompts"]["ru"])
        self.assertTrue(self.run_cli("sync-chat")["auto_publish"])
        path.write_text("")
        self.assert_ship_denied("chat_publication_not_authorized")

    def test_auto_labels_and_required_checks_from_base(self):
        policy = self.wt / ".github/deliver.json"
        policy.parent.mkdir()
        policy.write_text(json.dumps(dict(label_rules={"patch": ["product"]},
                                          required_checks=["base-test"])))
        self.git("add", ".github/deliver.json")
        self.git("commit", "-m", "policy")
        self.diff_base = "HEAD"
        gate = self.gate(auto_publish=True, auto_labels=True, labels=["requested"],
                         message="patch", required_checks=["extra"])
        self.assertEqual(gate["publication_plan"]["labels"], ["patch", "requested"])
        self.assertEqual(gate["analysis"]["required_checks"], ["base-test", "extra"])
        self.assertEqual(gate["analysis"]["label_matches"], {"patch": ["product"]})
