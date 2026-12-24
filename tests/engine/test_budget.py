"""Whole-flow limits, including work delegated outside the CLI."""
from datetime import datetime, timezone
import json
import os
import time
from unittest.mock import patch

import test_cli
from harness import Sandbox


class Budget(Sandbox):
    cmd = test_cli.CommandTests.cmd
    args = test_cli.CommandTests.args
    reports = test_cli.CommandTests.reports

    def setUp(self):
        super().setUp()
        self.data = self.wt / ".agents/deliver"
        self.data.mkdir(parents=True)
        (self.data / "plan.md").write_text("confirmed")
        self.config = self.data / "config.json"
        os.environ["CODEX_THREAD_ID"] = "root"

    def init(self, **limits):
        self.config.write_text(json.dumps(dict(product=["product"], tests=["test.py"],
                                               test=["true"], task_budget=limits)))
        return self.cmd("init", "--host", "codex", "--base", "main", "--route", "light",
                        "--config", self.config)

    def test_seconds(self):
        s = self.init(seconds=1)
        time.sleep(1.05)
        for command in ("next", "resume", "status"):
            view = self.cmd(command, "--compact")
            self.assertEqual(view["task_budget"]["reached"], ["seconds"])
            if command != "status":
                self.assertEqual(view["instructions"]["actions"], ["abort"])
                self.assertEqual(view["instructions"]["required_roles"], ["operator"])
                self.assertEqual(view["instructions"]["section"], "Task budget")
        for args in [self.args(s), ["handoff"], ["preflight"], ["read", "--consumer", "x", "product"]]:
            self.cmd(*args, error="task_budget_paused")
        self.assertEqual(self.cmd(*self.args(s, "abort"))["step"], "aborted")

    def test_review_and_extension(self):
        s = self.init(review_cycles=1)
        (self.wt / "product").write_text("fixed")
        s = self.cmd(*self.args(s))
        (self.wt / "test.py").write_text("pass")
        s = self.cmd(*self.args(s))
        s = self.cmd("run", *self.args(s)[2:])
        self.reports(s)
        review = self.args(s)
        s = self.cmd(*review)
        self.assertEqual(s["step"], "gate_b")
        self.assertEqual(s["task_budget"]["reached"], ["review_cycles"])
        self.assertTrue(self.cmd(*review)["duplicate"])
        self.cmd(*self.args(s, "approve"), error="task_budget_paused")
        args = ["extend-budget", "--flow", s["flow_id"], "--rev", str(s["revision"]),
                "--limits", '{"review_cycles":2}']
        self.cmd(*args, error="operator_terminal_required")
        from deliver_engine import cli, decisions, store
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.wt)
        token = decisions.token(store.load(store.STATE))

        def operator(argv, reply):
            with patch("sys.argv", ["deliver-engine", *argv]), patch("sys.stdin.isatty", return_value=True), \
                    patch("sys.stderr.isatty", return_value=True), patch("builtins.input", return_value=reply), \
                    patch("builtins.print"):
                return cli.main()

        self.assertEqual(operator(args, "approve " + token), 1)
        self.assertTrue(self.cmd("next")["task_budget"]["paused"])
        self.assertEqual(operator(args, 'extend-budget {"review_cycles":2} ' + token), 0)
        after = self.cmd("resume")
        self.assertEqual(after["revision"], s["revision"])
        self.assertEqual(after["task_budget"]["used"]["review_cycles"], 1)
        self.assertFalse(after["task_budget"]["paused"])
        self.assertEqual(after["gates"]["gate_b"], "waiting")
        self.cmd(*self.args(after, "approve"), error="operator_terminal_required")
        self.cmd(*args, error="invalid_budget_increase")
        self.assertEqual(operator(self.args(after, "approve"), "approve " + token), 0)
        self.assertEqual(self.cmd("next")["step"], "publish")

    def usage(self, s, sid="root", costs=True):
        now = datetime.now(timezone.utc).isoformat()
        paths, prices = [], {}
        for name in (sid, sid+"-worker", sid+"-guardian"):
            path = self.root / name
            paths.append(str(path))
            meta = dict(id=name, parent_thread_id=sid if name != sid else None)
            usage = dict(input_tokens=8, cached_input_tokens=6, output_tokens=2,
                         reasoning_output_tokens=1)
            record = dict(thread_id=name, session_id=sid, root_turn_id="turn",
                          response_id=name, usage=usage)
            if name.endswith("guardian"):
                record["model"] = "codex-auto-review"
            prices[name] = 0.1
            path.write_text(json.dumps(dict(type="session_meta", payload=meta))+"\n"+
                            json.dumps(dict(type="token_usage_record", timestamp=now, payload=record))+"\n")
        manifest = self.data / "budget-usage.json"
        doc = json.loads(manifest.read_text()) if manifest.exists() else dict(
            flow_id=s["flow_id"], rollouts=[], turns={}, cost_usd={})
        doc["rollouts"].extend(paths + paths)
        doc["turns"][sid] = ["turn"]
        doc["measured_at"] = now
        if costs:
            doc["cost_usd"].update(prices)
        manifest.write_text(json.dumps(doc))
        return manifest

    def test_resume_requires_sessions_even_before_first_checkpoint(self):
        s = self.init(tokens=25)
        path = self.usage(s)
        self.assertTrue(self.cmd("next")["task_budget"]["paused"])
        os.environ["CODEX_THREAD_ID"] = "other"
        self.usage(s, "other")
        complete = json.loads(path.read_text())
        partial = dict(complete, turns={"other": ["turn"]}, rollouts=[str(self.root / "other")])
        path.write_text(json.dumps(partial))
        budget = self.cmd("resume")["task_budget"]
        self.assertTrue(budget["paused"])
        self.assertEqual(budget["usage_issue"], "missing_session")
        self.cmd(*self.args(s), error="task_budget_paused")
        path.write_text(json.dumps(complete))
        restored = self.cmd("resume")["task_budget"]
        self.assertEqual(restored["used"]["tokens"], 60)
        self.assertEqual(restored["reached"], ["tokens"])

    def test_resume_new_metered_session_before_review_main(self):
        self.config.write_text(json.dumps(dict(product=["product"], tests=["test.py"], test=["true"],
                                               main_checkout="interactive", task_budget={"tokens": 100})))
        s = self.cmd("init", "--host", "codex", "--base", "main", "--route", "light",
                     "--config", self.config)
        self.usage(s)
        (self.main / "product").write_text("private change")
        os.environ["CODEX_THREAD_ID"] = "other"
        self.assertEqual(self.cmd("next")["task_budget"]["usage_issue"], "resume_required")
        self.assertTrue(self.cmd("resume")["task_budget"]["paused"])
        self.usage(s, "other")
        restored = self.cmd("next")
        self.assertEqual(restored["task_budget"]["used"]["tokens"], 60)
        self.assertEqual(restored["reason"], "main_confirmation_required")
        self.cmd("review-main", "--flow", s["flow_id"], "--rev", "0", error="operator_terminal_required")

    def test_preflight_does_not_checkpoint(self):
        s = self.init(tokens=50)
        self.usage(s)
        path = self.data / "state.json"
        before = path.read_bytes()
        self.assertEqual(self.cmd("preflight")["task_budget"]["used"]["tokens"], 30)
        self.assertEqual(path.read_bytes(), before)
        self.usage(s, "other")
        self.cmd("preflight", error="task_budget_paused")
        self.assertEqual(path.read_bytes(), before)

    def test_tokens_resume_and_missing_data(self):
        s = self.init(tokens=50)
        self.assertIn("tokens", s["task_budget"]["unavailable"])
        self.cmd(*self.args(s), error="task_budget_paused")
        manifest = self.usage(s, costs=False)
        b = self.cmd("resume")["task_budget"]
        self.assertEqual(b["used"]["tokens"], 30)
        self.assertIn("cost_usd", b["unavailable"])
        self.assertFalse(b["paused"])
        os.environ["CODEX_THREAD_ID"] = "other"
        self.assertTrue(self.cmd("resume")["task_budget"]["paused"])
        self.usage(s, "other")
        b = self.cmd("resume")["task_budget"]
        self.assertEqual(b["reached"], ["tokens"])
        self.assertEqual(b["used"]["tokens"], 60)
        self.assertEqual(set(b["actors"]), {"main", "subagents", "auto_review"})
        self.assertEqual(b["actors"]["main"]["cached_input_tokens"], 12)
        manifest.write_text("{}")
        self.assertEqual(self.cmd("resume")["task_budget"]["used"]["tokens"], 60)
        self.cmd(*self.args(s), error="task_budget_paused")

    def test_cost(self):
        s = self.init(cost_usd=0.3)
        self.usage(s)
        b = self.cmd("next")["task_budget"]
        self.assertEqual(b["used"]["cost_usd"], 0.3)
        self.assertEqual(b["actors"]["auto_review"]["cost_usd"], 0.1)
        self.assertEqual(b["reached"], ["cost_usd"])
        self.cmd(*self.args(s), error="task_budget_paused")

    def test_bad_samples_and_unrelated_usage(self):
        s = self.init(tokens=31, cost_usd=1)
        manifest = self.usage(s)
        doc = json.loads(manifest.read_text())
        worker = self.root / "root-worker"
        original = worker.read_text()
        other = json.loads(original.splitlines()[1])
        other["payload"].update(root_turn_id="unrelated", response_id="unused")
        worker.write_text(original + json.dumps(other) + "\n")
        b = self.cmd("resume")["task_budget"]
        self.assertFalse(b["paused"])
        self.assertEqual(b["used"]["tokens"], 30)
        other["payload"].update(root_turn_id="turn", response_id="root-worker")
        other["payload"]["usage"]["input_tokens"] = 10
        worker.write_text(original + json.dumps(other) + "\n")
        self.assertEqual(self.cmd("next")["task_budget"]["usage_issue"], "conflicting_response")
        worker.write_text(original)
        doc["rollouts"] = [doc["rollouts"][0]]
        manifest.write_text(json.dumps(doc))
        self.assertEqual(self.cmd("resume")["task_budget"]["usage_issue"], "usage_regression")
        doc["measured_at"] = "2001-01-01T00:00:00Z"
        manifest.write_text(json.dumps(doc))
        self.assertEqual(self.cmd("next")["task_budget"]["usage_issue"], "missing_or_stale_sample")

    def test_missing_cost_pauses(self):
        s = self.init(cost_usd=1)
        self.usage(s, costs=False)
        b = self.cmd("next")["task_budget"]
        self.assertTrue(b["paused"])
        self.assertIsNone(b["used"]["cost_usd"])
        self.assertEqual(b["used"]["tokens"], 30)

    def test_ci_and_publish_pause_before_external_actions(self):
        from deliver_engine import store
        s = self.init(tokens=10)
        self.usage(s)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.wt)
        state = store.load(store.STATE)
        state["gates"]["gate_b"] = "approved"
        for step in ("publish", "ci"):
            state["step"] = state["journal"][-1]["next_step"] = step
            if step == "ci":
                state.update(forge="github", pushed_sha=state["diff_base"], mr_id="1")
            store.persist(state)
            binding = ["--flow", s["flow_id"], "--rev", "0"]
            self.cmd("ship", *binding, error="task_budget_paused")
            if step == "ci":
                self.cmd("run", *binding, "--id", "poll", error="task_budget_paused")
                self.cmd("reconcile", error="task_budget_paused")
            self.assertEqual(self.cmd("resume")["reason"], "task_budget_paused")
            self.assertEqual(store.load(store.STATE)["revision"], 0)

    def test_limits_and_combined_cycles(self):
        from deliver_engine import budget, store
        for limits in ({}, {"usd": 12}, {"seconds": 0}, {"tokens": True},
                       {"review_cycles": 1.5}, {"cost_usd": float("inf")}):
            with self.assertRaisesRegex(ValueError, "invalid_task_budget"):
                budget.validate(limits)
        self.init(review_cycles=2)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.wt)
        s = store.load(store.STATE)
        s["cycles"].update(spec_review=1, code_review=2, green_loop=5)
        self.assertEqual(budget.report(s)["used"]["review_cycles"], 3)
        self.assertTrue(budget.report(s)["paused"])
