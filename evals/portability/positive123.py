"""Success paths on the staged release. The receipt test requires a disposable Linux account."""
import json
import os
from pathlib import Path
import pty
import pwd
import shutil
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "engine-rs"), str(Path(__file__).resolve().parent)]
import operator_contract
import test_chat
from stage123 import stage
from deliver_engine import decisions, store

BINARY, PROBE = [Path(p).resolve() for p in sys.argv[1:3]] if __name__ == "__main__" else (None, None)


class Installed(test_chat.ChatFixture):
    prompt = operator_contract.Operator.prompt

    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        package = self.root / "installed"
        stage(BINARY, package)
        self.engine = package / "plugin/bin/deliver-engine"
        self.tools = self.root / "path"
        self.tools.mkdir()
        for name in ("git", "true"):
            (self.tools / name).symlink_to(shutil.which(name))
        self.log = self.root / "attempts"
        for name in ("sh", "bash", "jq", "python", "python3"):
            (self.tools / name).symlink_to(PROBE)
        os.environ.update(PATH=str(self.tools), AUDIT_LOG=str(self.log),
                          DELIVER_NOTIFY_DRY_RUN="1")
        self.addCleanup(self.assert_no_interpreter)

    def assert_no_interpreter(self):
        self.assertFalse(self.log.exists(), self.log.read_text() if self.log.exists() else "")

    def run_cli(self, *args, error=None):
        if args[0] == "init" and "--forge" in args:
            args = list(args)
            args[args.index("--forge") + 1] = self.forge
        p = subprocess.run([self.engine, *args], cwd=self.wt, capture_output=True,
                           timeout=40, text=True)
        self.assertEqual(p.returncode, int(bool(error)), p)
        result = json.loads(p.stderr if error else p.stdout)
        if error:
            self.assertEqual(result["reason"], error)
        return result


class Positive(Installed):
    def approve_fixture(self, args):
        # Only for the synthetic worktree. No external origin or real operator account.
        state = store.load(store.STATE)
        self.assertEqual(state["worktree"], str(self.wt))
        self.assertTrue(state["step"].startswith("gate_"))
        master, slave = pty.openpty()
        try:
            with subprocess.Popen([self.engine, *args], stdin=slave, stderr=slave,
                                  stdout=subprocess.PIPE, cwd=self.wt) as child:
                os.write(master, ("approve " + decisions.token(state) + "\n").encode())
                out = child.communicate(timeout=20)[0]
                self.assertEqual(child.returncode, 0, out)
                return json.loads(out)
        finally:
            os.close(master)
            os.close(slave)

    def route(self, route, order):
        first = order == "tests-first"
        suite = self.root / "suite"
        shutil.copy2(PROBE, suite)
        cfg = dict(product=["product"], contracts=["api"], tests=["test.txt"],
                   test=[str(suite), "--check"], notifications=False)
        if first:
            cfg.update(test=[str(suite)], expected_failure="broken", regression=dict(
                format="junit", id="target", path="test.txt", targeted=True))
        config = self.data / "config.json"
        config.write_text(json.dumps(cfg))
        view = self.run_cli("init", "--config", config, "--base", "main", "--order", order,
                            "--route", route, "--class", "patch" if route == "light" else "major",
                            "--host", "test", "--data-class", "fixture")

        def advance(step):
            nonlocal view
            self.assertEqual(view["step"], step)
            gate = step.startswith("gate_")
            args = ["event", "approve" if gate else step, "--id", step,
                    "--flow", view["flow_id"], "--rev", str(view["revision"])]
            view = self.approve_fixture(args) if gate else self.run_cli(*args)
            self.assertEqual(view["revision"], int(args[-1]) + 1)

        def reports():
            for role, name in view["reports"].items():
                if role != "deliver-spec-linter":
                    Path(name).write_text(json.dumps(dict(view["report_fields"], reviewer=role,
                                                          verdict="NO_OBJECTIONS", issues=[])))

        product = self.wt / "product"
        test = self.wt / "test.txt"
        if route == "prototype-first":
            product.write_text("draft")
            advance("spike")
            advance("gate_spike")
            product.write_text("initial")
        if route == "contract-first":
            (self.wt / "api").write_text("normalize_email(str) -> str")
            advance("contract")
            advance("gate_contract")
        if route != "light":
            shutil.copyfile(ROOT / "evals/fixtures/specs/clean-small-feature.md", self.data / "spec.md")
            advance("spec")
            reports()
            advance("spec_review")
            advance("gate_a")
        if first:
            test.write_text("fixed")
            advance("red")
        product.write_text("fixed")
        advance("implement")
        if not first:
            test.write_text("fixed")
            advance("tests")
        advance("green")
        reports()
        advance("review")
        self.assertEqual(self.run_cli("resume")["step"], "gate_b")
        self.assertFalse(self.run_cli("evidence")["blockers"])
        advance("gate_b")
        self.assertEqual(view["step"], "publish")
        self.assert_main_intact()

    def test_operator(self):
        config = self.data / "config.json"
        config.write_text(json.dumps(dict(product=["product"], tests=["test.py"], test=["true"],
                                          main_checkout="interactive", task_budget=dict(seconds=100))))
        state = self.run_cli("init", "--config", config, "--route", "light", "--base", "main")
        def binding():
            return ["--flow", state["flow_id"], "--rev", str(state["revision"])]
        with self.prompt(self.engine, ["extend-budget", *binding(), "--limits", '{"seconds":150}']) as (_, reply, send):
            self.assertEqual(send(reply)["task_budget"]["limits"]["seconds"], 150)
        (self.main / "product").write_text("private change")
        with self.prompt(self.engine, ["review-main", *binding()]) as (preview, reply, send):
            self.assertEqual(preview["files"]["modified"], ["product"])
            self.assertFalse(send(reply)["paused"])
        self.assertEqual((self.main / "product").read_text(), "private change")
        state = self.run_cli("next")
        (self.wt / "product").write_text("fixed")
        state = self.run_cli("event", "implement", *binding(), "--id", "impl")
        (self.wt / "test.py").write_text("pass")
        state = self.run_cli("event", "tests", *binding(), "--id", "tests")
        args = ["run", *binding(), "--id", "green"]
        self.assertEqual(self.run_cli(*args)["step"], "review")
        self.assertTrue(self.run_cli(*args)["duplicate"])

    def test_migrate(self):
        cfg = self.data / "config.json"
        cfg.write_text(json.dumps(dict(product=["product"], tests=["test.py"], test=["true"])))
        raw = json.dumps(dict(version=1, route="light", branch="feature/demo",
                         worktree=str(self.wt), base="main", current_step=6,
                         current_step_name="code review", cycles=dict(spec_review=0,
                         code_review=1, green_loop=2), gates=dict(gate_b="waiting"))).encode()+b"\r\n"
        (self.data / "state.json").write_bytes(raw)
        self.assertEqual(self.run_cli("migrate", "--config", cfg)["step"], "green")
        self.assertEqual((self.data / "state.v1.json").read_bytes(), raw)
        self.assertEqual(self.run_cli("next")["step"], "green")
        self.assert_main_intact()


class Receipts(Installed):
    def publish(self, forge):
        # Never place synthetic transcripts in a developer's real account.
        self.assertEqual((sys.platform, os.getuid(), pwd.getpwuid(os.getuid()).pw_dir),
                         ("linux", 65534, "/nonexistent"))
        self.assertTrue(os.path.ismount("/nonexistent"))
        self.assertEqual(os.environ["GIT_ALLOW_PROTOCOL"], "file")
        self.assertEqual(self.git("remote", "get-url", "--push", "origin"), str(self.remote))
        self.forge = forge
        self.host = "codex" if forge == "gitlab" else "claude"
        if self.host == "codex":
            os.environ.update(CODEX_THREAD_ID=self.sid, CODEX_HOME=str(self.root / "installed/codex"))
        view = self.gate(auto_publish=True, labels=["gate-change", "team one"],
                         message="fix demo", notifications=False)
        transcript = self.record_message(view["chat_replies"]["approve"], question=view["chat_prompts"]["ru"])
        self.run_cli("sync-chat", error="host_message_not_verified")
        receipt = Path("/nonexistent") / transcript.relative_to(self.root)
        receipt.parent.mkdir(parents=True, exist_ok=True)
        with receipt.open("xb") as out:
            out.write(transcript.read_bytes())
        self.addCleanup(receipt.unlink)
        if self.host == "codex":
            hooks = Path(os.environ["CODEX_HOME"]) / "hooks.json"
            original = hooks.read_bytes()
            state = (self.data / "state.json").read_bytes()
            duplicate = json.loads(original)
            groups = duplicate["hooks"]["UserPromptSubmit"]
            groups.append(groups[0])
            for bad in (json.dumps(duplicate), '{"hooks":{},' + original.decode()[1:]):
                hooks.write_text(bad)
                self.run_cli("sync-chat", error="no_bound_chat_decision")
                self.assertEqual((self.data / "state.json").read_bytes(), state)
            hooks.write_bytes(original)
        ready = self.run_cli("sync-chat")
        self.assertEqual(ready["step"], "publish")
        self.run_cli("sync-chat", error="no_bound_chat_decision")
        for tool in ("gh", "glab"):
            (self.tools / tool).symlink_to(PROBE)
        os.environ["FAKE_REQUEST"] = str(self.root / "request")
        args = ["ship", "--polls", "1", "--flow", ready["flow_id"], "--rev", str(ready["revision"])]
        self.assertEqual(self.run_cli(*args)["step"], "ci")
        self.run_cli(*args, error="stale_ship_request")
        self.assertEqual(self.git("rev-list", "--count", "main..HEAD"), "1")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "feature/demo", cwd=self.remote))
        state = json.loads((self.data / "state.json").read_bytes())
        self.assertEqual(state["mr_id"], "42")
        self.assertEqual(sum(r["type"] == "published" for r in state["journal"]), 1)
        self.assert_main_intact()

    def test_github(self):
        self.publish("github")

    def test_gitlab(self):
        self.publish("gitlab")


for route in ("light", "spec", "contract-first", "prototype-first"):
    for order in ("tests-first", "code-first"):
        name = f"test_{route}_{order}".replace("-", "_")
        setattr(Positive, name, lambda self, r=route, o=order: self.route(r, o))


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0], *sys.argv[3:]], verbosity=2)
