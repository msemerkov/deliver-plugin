"""Paired CLI decisions through real pseudo-terminals in temporary linked worktrees."""

import json
import os
from pathlib import Path
import pty
import re
import select
import subprocess
import sys
import termios
import time
import unittest
from contextlib import contextmanager

sys.path.insert(0, str(Path(__file__).resolve().parent))
from context_contract import PY, RUST, Sandbox, answer
import test_main_checkout
from deliver_engine import decisions, measurement, store

PROMPT = re.compile(
    rb"(?:Type approve ([0-9a-f]{12}) or reject \1|extend-budget (\{.*\}) ([0-9A-F]{6}))\r?\n$"
)


class Operator(Sandbox):
    maxDiff = None
    cmd = test_main_checkout.MainCheckout.cmd
    start = test_main_checkout.MainCheckout.start
    args = test_main_checkout.MainCheckout.args
    reports = test_main_checkout.MainCheckout.reports
    gate = test_main_checkout.MainCheckout.gate
    transition = test_main_checkout.MainCheckout.transition
    begin = test_main_checkout.MainCheckout.begin

    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        self.data = store.STATE.parent
        self.data.mkdir(parents=True)
        (self.data / "plan.md").write_text("approved plan")
        self.config = self.data / "config.json"
        self.cfg = dict(product=["product"], tests=["test.py"], test=["true"])
        self.user = self.main / "product"
        self.path = store.STATE

    def request(self, limits=None):
        state = store.load(self.path)
        args = ["--shadow"] if self.path == store.SHADOW else []
        args += [
            "review-main" if limits is None else "extend-budget",
            "--flow",
            self.flow,
            "--rev",
            str(state["revision"]),
        ]
        if limits is not None:
            args += ["--limits", json.dumps(limits)]
        return args

    def denied(self, args, reason):
        before = self.path.read_bytes()
        for binary in (PY, RUST):
            code, result = answer(self, binary, self.wt, args)
            self.assertEqual((code, result["reason"]), (1, reason))
            self.assertEqual(self.path.read_bytes(), before)

    @contextmanager
    def prompt(self, binary, args):
        master, slave = pty.openpty()
        attr = termios.tcgetattr(slave)
        attr[3] &= ~termios.ECHO
        termios.tcsetattr(slave, termios.TCSANOW, attr)
        child = subprocess.Popen([binary, *args], stdin=slave, stderr=slave, stdout=subprocess.PIPE)
        try:
            data = b""
            deadline = time.monotonic() + 15
            while not (match := PROMPT.search(data)):
                if select.select([master], [], [], 0.1)[0]:
                    data += os.read(master, 65536)
                elif child.poll() is not None or time.monotonic() > deadline:
                    self.fail((args, data))
            self.assertNotIn(b"\x1b", data)
            if match[1]:
                preview = json.loads(data.split(b"\nVerify the main")[0])
                challenge = "approve " + match[1].decode()
            else:
                preview = json.loads(match[2])
                challenge = match[0].decode().strip()

            def respond(reply, error=None):
                os.write(master, (reply + "\n").encode())
                stdout = child.communicate(timeout=15)[0]
                tail = b""
                while select.select([master], [], [], 0)[0]:
                    tail += os.read(master, 65536)
                self.assertEqual(child.returncode, int(bool(error)), (stdout, tail))
                if error:
                    self.assertEqual(json.loads(tail)["reason"].split(":")[0], error)
                    return
                self.assertEqual(tail, b"")
                return json.loads(stdout)

            yield preview, challenge, respond
        finally:
            if child.poll() is None:
                child.kill()
            child.communicate()
            os.close(slave)
            os.close(master)

    def test_terminal_required(self):
        self.begin(main_checkout="interactive", task_budget={"review_cycles": 1})
        self.denied(self.request(), "operator_terminal_required")
        self.denied(self.request({"review_cycles": 2}), "operator_terminal_required")

    def pair(self, args, choice="approve"):
        before = self.path.read_bytes()

        def decide(binary):
            with self.prompt(binary, args) as (preview, challenge, respond):
                reply = challenge if choice == "approve" else challenge.replace("approve ", "reject ")
                out = respond(reply)
            state = store.load(self.path)
            self.assertEqual(
                state["journal"][: len(json.loads(before)["journal"])], json.loads(before)["journal"]
            )
            if "review-main" in args:
                row = state["journal"][-1]
                self.assertEqual(row["type"], "main_baseline")
                self.assertEqual(row["source"], "operator")
                self.assertRegex(row.pop("event_id"), r"^[a-f0-9]{12}4[a-f0-9]{3}[89ab][a-f0-9]{15}$")
                self.assertTrue(row.pop("at"))
                current = store.load(self.path)
                self.assertEqual(
                    json.loads((self.data / "progress.json").read_bytes()), store.progress(current)
                )
                self.assertEqual(
                    json.loads(next((self.main / ".git/deliver-metrics").glob("*.json")).read_bytes()),
                    measurement.project(current),
                )
            else:
                self.assertEqual(state["revision"], json.loads(before)["revision"])
                self.assertTrue(state["budget_extensions"][-1].pop("at"))
                out["task_budget"]["used"].pop("seconds")
            return preview, challenge, out, state

        expected = decide(PY)
        self.path.write_bytes(before)
        actual = decide(RUST)
        self.assertEqual(expected, actual)
        return actual

    def test_accept(self):
        self.begin(main_checkout="interactive")
        old = store.load(self.path)
        Path("product").write_text("pending")
        (self.main / "added").write_text("private change")
        (self.main / ".gitignore").unlink()
        self.git("add", "product", cwd=self.main)
        preview, challenge, result, state = self.pair(self.request())
        self.assertEqual(
            preview["files"], dict(added=["added"], deleted=[".gitignore"], modified=["product"])
        )
        self.assertEqual(challenge, "approve " + store.digest(preview)[:12])
        self.assertIn("index", preview)
        self.assertNotIn("private change", str(preview))
        self.assertFalse(result["paused"])
        self.assertEqual(state["before"], old["before"])
        self.assertEqual(self.user.read_text(), "private change")
        self.assertEqual(Path("product").read_text(), "pending")
        self.assertEqual(self.cmd("git-check")["git"]["changed_since_event"], ["product"])
        self.denied(self.request(), "main_checkout_unchanged")

    def test_reject(self):
        self.begin(main_checkout="interactive")
        old = store.load(self.path)
        args = self.request()
        preview, challenge, result, state = self.pair(args, "reject")
        self.assertTrue(result["paused"])
        self.assertEqual(old["main_before"], state["main_before"])
        self.denied(args, "stale_revision")
        self.assertEqual(self.cmd("next")["expected"], ["abort"])
        self.wrong(self.request(), challenge, "main_confirmation_required")
        self.pair(self.request())

    def wrong(self, args, reply, reason):
        before = self.path.read_bytes()
        for binary in (PY, RUST):
            with self.prompt(binary, args) as (_, challenge, respond):
                respond(reply(challenge) if callable(reply) else reply, reason)
            self.assertEqual(before, self.path.read_bytes())

    def test_bad_reply(self):
        self.begin(main_checkout="interactive")
        self.wrong(self.request(), "approve", "main_confirmation_required")
        self.wrong(self.request(), "approve wrong", "main_confirmation_required")

    def test_limits(self):
        self.begin(task_budget={"tokens": 100, "cost_usd": 0.2, "seconds": 100})
        args = self.request({"tokens": 150, "cost_usd": 0.25})
        self.user.write_text("unsaved user edits")
        self.wrong(args, lambda r: r.replace("150", "151"), "confirmation_mismatch")
        preview, challenge, out, state = self.pair(args)
        self.assertEqual(
            challenge, 'extend-budget {"cost_usd":0.25,"tokens":150} ' + decisions.token(state)
        )
        self.assertEqual(out["task_budget"]["limits"], dict(seconds=100, tokens=150, cost_usd=0.25))
        self.assertTrue(out["task_budget"]["paused"])
        self.denied(args, "invalid_budget_increase")
        self.denied(self.request({"tokens": 140}), "invalid_budget_increase")
        self.pair([*self.request({"tokens": 160}), "--compact"])
        self.assert_main_intact()

    def test_invalid_budget(self):
        self.begin(task_budget={"tokens": 100})
        for limits in ({}, {"tokens": True}, {"tokens": 101.5}, {"tokens": 0}, {"other": 1}):
            self.denied(self.request(limits), "invalid_task_budget")
        for limits in ({"seconds": 180}, {"tokens": 100}, {"tokens": 99}):
            self.denied(self.request(limits), "invalid_budget_increase")
        args = self.request({"tokens": 120})
        args[args.index("--rev") + 1] = "3"
        self.denied(args, "stale_budget_request")

    def test_strict(self):
        self.begin()
        self.denied(self.request(), "main_checkout_strict")
        self.denied(self.request({"seconds": 90}), "no_active_budget")
        self.denied(["--shadow", *self.request()], "enforce_only")

    def test_sanitized_preview(self):
        self.begin(main_checkout="interactive")
        (self.main / "unsafe\x1b[2J").touch()
        (self.main / "изменение").touch()
        (self.main / "password=private").touch()
        preview, _, _, _ = self.pair(self.request())
        self.assertNotIn("password=private", str(preview))

    def test_change_during_prompt(self):
        self.begin(main_checkout="interactive")
        before = self.path.read_bytes()
        for path in (self.user, Path("product"), self.data / "plan.md"):
            original = path.read_bytes()
            for binary in (PY, RUST):
                with (
                    self.subTest(path=path, binary=binary),
                    self.prompt(binary, self.request()) as (_, challenge, respond),
                ):
                    path.write_text("late edit")
                    respond(challenge, "main_preview_changed")
                    self.assertEqual(self.path.read_bytes(), before)
                    self.assertEqual(path.read_text(), "late edit")
                    path.write_bytes(original)

    def test_concurrent_review(self):
        self.begin(main_checkout="interactive")
        before = self.path.read_bytes()
        for first, second in ((RUST, PY), (PY, RUST)):
            self.path.write_bytes(before)
            args = self.request()
            with self.prompt(first, args) as (_, challenge, respond):
                with self.prompt(second, args) as (_, other, accept):
                    self.assertEqual(challenge, other)
                    accept(other.replace("approve", "reject"))
                saved = self.path.read_bytes()
                respond(challenge, "main_preview_changed")
                self.assertEqual(self.path.read_bytes(), saved)
                self.assertEqual(store.load(self.path)["revision"], 1)

    def test_extension_invalidates_open_review(self):
        self.begin(main_checkout="interactive", task_budget={"review_cycles": 1})
        before = self.path.read_bytes()
        for first, second in ((RUST, PY), (PY, RUST)):
            self.path.write_bytes(before)
            with self.prompt(first, self.request()) as (_, challenge, respond):
                with self.prompt(second, self.request({"review_cycles": 2})) as (_, other, accept):
                    accept(other)
                saved = self.path.read_bytes()
                respond(challenge, "main_preview_changed")
                self.assertEqual(self.path.read_bytes(), saved)
                self.assertEqual(store.load(self.path)["revision"], 0)

    def test_extension_lock_and_external_change(self):
        import fcntl

        self.begin(task_budget={"seconds": 100})
        args = self.request({"seconds": 200})
        with self.prompt(RUST, args) as (_, challenge, respond):
            with (self.data / "engine.lock").open("rb") as lock:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            state = store.load(self.path)
            state["session_id"] = "different"
            store.persist(state)
            updated = self.path.read_bytes()
            respond(challenge, "stale_budget_request")
            self.assertEqual(self.path.read_bytes(), updated)

    def test_gate_budget(self):
        self.gate(task_budget={"review_cycles": 1})
        self.user.write_text("operator edit")
        self.denied(
            self.request(), "task_budget_paused: inspect next, refresh usage, extend-budget or abort"
        )
        self.user.write_text("unsaved user edits")
        self.wrong(
            self.request({"review_cycles": 2}),
            lambda r: "approve " + r.split()[-1],
            "confirmation_mismatch",
        )
        _, _, out, state = self.pair(self.request({"review_cycles": 2}))
        self.assertEqual(out["task_budget"]["used"]["review_cycles"], 1)
        self.assertFalse(out["task_budget"]["paused"])
        self.assertEqual(state["gates"]["gate_b"], "waiting")
        self.assertEqual(state["step"], "gate_b")
        self.assertIn("approve", self.cmd("next")["expected"])

    def test_budget_changes_during_prompt(self):
        import test_budget

        os.environ["DELIVER_SESSION_ID"] = "root"
        self.begin(main_checkout="interactive", task_budget={"cost_usd": 1})
        manifest = test_budget.Budget.usage(self, store.load(self.path))
        usage = manifest.read_bytes()
        lines = (self.root / "root").read_text().splitlines()
        extra = json.loads(lines[-1])
        extra["payload"]["response_id"] = "later"
        (self.root / "extra").write_text(lines[0] + "\n" + json.dumps(extra) + "\n")
        before = self.path.read_bytes()
        for binary in (PY, RUST):
            manifest.write_bytes(usage)
            self.path.write_bytes(before)
            with self.prompt(binary, self.request()) as (_, challenge, respond):
                doc = json.loads(usage)
                doc["rollouts"].append(str(self.root / "extra"))
                doc["cost_usd"]["later"] = 3
                manifest.write_text(json.dumps(doc))
                respond(challenge, "task_budget_paused")
            state = store.load(self.path)
            self.assertEqual(state["revision"], 0)
            self.assertEqual(state["main_before"], json.loads(before)["main_before"])
            self.assertGreater(state["budget_sample"]["cost_usd"], 1)

    def test_shadow(self):
        self.config.write_text(json.dumps(dict(self.cfg, task_budget={"seconds": 20})))
        self.flow = self.start(shadow=True)["flow_id"]
        self.path = store.SHADOW
        self.pair(self.request({"seconds": 30}))
        self.assertFalse(store.STATE.exists())
        self.assertFalse((self.data / "progress.json").exists())

    def test_scope_and_gate(self):
        self.gate()
        self.user.write_text("user changes")
        Path("product").write_text("pending")
        Path("outside").touch()
        self.denied(self.request(), "outside_scope:outside")
        Path("outside").unlink()
        old = store.load(self.path)
        _, _, _, state = self.pair(self.request())
        for field in ("snapshot", "before", "last_checks", "approvals", "gates"):
            self.assertEqual(old[field], state[field])
        for binary in (PY, RUST):
            code, result = answer(self, binary, self.wt, ["next"])
            self.assertEqual(code, 0)
            self.assertNotIn("approve", result["expected"])

    def test_index_only(self):
        self.begin(main_checkout="interactive")
        self.user.write_text("unsaved user edits")
        self.git("add", "product", cwd=self.main)
        tree = self.git("write-tree", cwd=self.main)
        preview, _, _, _ = self.pair(self.request())
        self.assertFalse(any(preview["files"].values()))
        self.assertIn("index", preview)
        self.assertEqual(tree, self.git("write-tree", cwd=self.main))

    def test_staged_publish(self):
        self.gate()
        self.transition("approve")
        self.user.write_text("operator edit")
        self.git("add", "product")
        tree = self.git("write-tree")
        Path("product").write_text("another change")
        self.denied(self.request(), "HEAD_or_index_changed")
        Path("product").write_text("fixed")
        self.pair(self.request())
        self.assertEqual(tree, self.git("write-tree"))
        self.assertEqual(self.cmd("preflight")["step"], "publish")

    def test_inactive_flow(self):
        self.begin(main_checkout="interactive", task_budget={"seconds": 100})
        self.user.write_text("unsaved user edits")
        self.transition("abort")
        self.denied(self.request(), "main_review_unavailable")
        self.denied(self.request({"seconds": 200}), "no_active_budget")

    def test_stale_budget_challenge(self):
        self.begin(main_checkout="interactive", task_budget={"seconds": 100})
        args = self.request({"seconds": 120})
        with self.prompt(PY, args) as (_, old, respond):
            respond("cancel", "confirmation_mismatch")
        self.pair(self.request(), "reject")
        self.denied(args, "stale_budget_request")
        self.wrong(self.request({"seconds": 120}), old, "confirmation_mismatch")

    def test_review_wrong_flow_and_pending_write(self):
        self.begin(main_checkout="interactive")
        args = self.request()
        args[args.index("--flow") + 1] = "another"
        self.denied(args, "invalid_flow_or_event_id")
        state = store.load(self.path)
        state["publication"] = {"intent": "push"}
        store.persist(state)
        self.denied(self.request(), "main_review_unavailable")

    def test_metered_extension(self):
        import test_budget

        os.environ["DELIVER_SESSION_ID"] = "root"
        self.begin(task_budget={"tokens": 20, "cost_usd": 0.2})
        self.user.write_text("unsaved user edits")
        test_budget.Budget.usage(self, store.load(self.path))
        _, _, out, state = self.pair(self.request({"cost_usd": 0.4, "tokens": 31}))
        self.assertEqual(state["budget_sample"]["tokens"], 30)
        self.assertEqual(out["task_budget"]["used"]["cost_usd"], 0.3)
        self.assertFalse(out["task_budget"]["paused"])
        self.assertEqual(len(state["journal"]), 1)

    def test_main_decision_keeps_gate_proof(self):
        gate = self.gate()
        self.user.write_text("after review")
        self.pair(self.request())
        self.assertEqual(self.cmd("evidence")["blockers"], [])
        for binary in (PY, RUST):
            code, result = answer(self, binary, self.wt, ["next"])
            self.assertEqual(code, 0)
            self.assertIn("approve", result["expected"])
            self.assertEqual(result["snapshot"], gate["snapshot"])

    def test_interrupted_prompt(self):
        self.begin(main_checkout="interactive", task_budget={"seconds": 100})
        before = self.path.read_bytes()
        for args in (self.request(), self.request({"seconds": 200})):
            with self.prompt(RUST, args):
                pass
            self.assertEqual(self.path.read_bytes(), before)
        self.pair(self.request())


if __name__ == "__main__":
    unittest.main()
