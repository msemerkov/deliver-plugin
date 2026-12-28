"""Offline recovery, session binding and per-worktree isolation against Python 2.8."""

import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from context_contract import PY, RUST, Sandbox
import ci_contract
import test_batch
import test_budget
from deliver_engine import store, measurement


class Resume(Sandbox):
    start = ci_contract.Flow.start
    args = ci_contract.Flow.args
    invoke = ci_contract.Flow.invoke
    github = ci_contract.Flow.github
    pair = ci_contract.Flow.pair
    maxDiff = None

    def test_ci_rebind(self):
        self.start()
        os.environ["DELIVER_SESSION_ID"] = "new"
        result = self.pair(["resume"], self.github("PENDING"))
        state = store.load(store.STATE)
        self.assertEqual(state["session_id"], "new")
        self.assertEqual(state["journal"][-1]["event_id"], "resume-ci-2")
        self.assertEqual(result["ci_status"], "running")
        self.pair(["resume", "--compact"], self.github())
        os.environ["DELIVER_SESSION_ID"] = "ignored"
        self.pair(["resume"], [])
        self.assertEqual(store.load(store.STATE)["session_id"], "new")

    def test_paused_no_observation(self):
        self.start()
        state = store.load(store.STATE)
        state["config"]["task_budget"] = {"tokens": 100}
        store.persist(state)
        os.environ["DELIVER_SESSION_ID"] = "metered"
        # Missing usage must keep the flow paused even on the CI step.
        before = store.STATE.read_bytes()
        for binary in (PY, RUST):
            store.STATE.write_bytes(before)
            code, result = self.invoke(binary, ["resume"], [])
            self.assertEqual(code, 0, result)
            self.assertTrue(result["task_budget"]["paused"])
            self.assertEqual(store.load(store.STATE)["journal"], state["journal"])

    def test_pending_decision(self):
        self.start()
        state = store.load(store.STATE)
        state["step"] = "gate_b"
        state["gates"]["gate_b"] = "waiting"
        store.append(state, "review", "c" * 64, "review", "ci", "engine")
        store.persist(state)
        out = self.pair(["resume"], self.github())
        self.assertEqual(out["revision"], state["revision"])
        self.assertEqual(out["step"], "gate_b")
        self.assertEqual(out["previous_ci"]["status"], "success")

    def test_bad_head(self):
        self.start()
        os.environ["DELIVER_SESSION_ID"] = "not-saved"
        tape = self.github("PENDING")
        tape[0][1]["headRefOid"] = "0" * 40
        self.pair(["resume"], tape, "PR head changed")

    def test_corrective_work(self):
        self.start()
        self.pair(self.args(), self.github("FAILURE"))
        Path("product").write_text("new work")
        self.assertEqual(self.pair(["resume"], self.github())["step"], "implement")
        self.assertEqual(store.load(store.STATE)["previous_ci"]["status"], "success")
        self.assertEqual(Path("product").read_text(), "new work")
        self.pair(["resume"], self.github())

    def test_restore_approval(self):
        self.start()
        self.pair(self.args(), self.github("FAILURE"))
        self.assertEqual(self.pair(["resume"], self.github())["step"], "done")

    def test_gitlab_no_automatic_poll(self):
        self.start("gitlab")
        self.pair(["resume"], [])

    def test_no_history(self):
        self.start()
        self.pair(self.args(), self.github("FAILURE"))
        state = store.load(store.STATE)
        state["journal"][2]["evidence"]["mr_id"] = "22"
        store.persist(state)
        self.pair(["resume"], [], "unverified_publication_history")


class Batch(Sandbox):
    start = ci_contract.Flow.start
    github = ci_contract.Flow.github
    state = test_batch.Batch.state
    maxDiff = None

    def prepare(self):
        self.start()
        os.chdir(self.main)
        os.environ["DELIVER_SESSION_ID"] = "do-not-bind"

    def compare(self, tape, errors=False, dry=False):
        args = ["reconcile", "--all"] + (["--dry-run"] if dry else [])
        paths = [p for p in self.root.glob("*/.agents/deliver/state.json") if not p.is_symlink()]
        before = {p: p.read_bytes() for p in paths}

        def call(binary):
            self.queue.write_text(json.dumps(tape))
            env = dict(os.environ, PATH=str(self.tools) + os.pathsep + os.environ["PATH"])
            proc = subprocess.run([binary, *args], text=True, env=env, capture_output=True, timeout=25)
            self.assertEqual((proc.returncode, proc.stderr), (int(errors), ""), proc)
            self.assertFalse(self.queue.with_suffix(".error").exists(), proc)
            self.assertEqual(json.loads(self.queue.read_bytes()), [], proc)
            result = json.loads(proc.stdout)
            self.assertNotIn("private diagnostic", proc.stdout)
            states = {}
            for p, raw in before.items():
                if dry or p.read_bytes() == raw:
                    self.assertEqual(p.read_bytes(), raw)
                    continue
                state = json.loads(p.read_bytes())
                self.assertEqual(state.pop("checksum"), store.digest(state))
                self.assertEqual(state["session_id"], json.loads(raw)["session_id"])
                self.assertEqual(
                    json.loads((p.parent / "progress.json").read_bytes()), store.progress(state)
                )
                state["journal"][-1].pop("at")
                states[p] = state
            return result, states

        expected = call(PY)
        for p, raw in before.items():
            if raw != p.read_bytes():
                p.write_bytes(raw)
        actual = call(RUST)
        self.assertEqual(expected, actual)
        self.assert_main_intact()
        return actual[0]

    def test_dry_apply_repeat(self):
        self.prepare()
        tape = self.github(pr="MERGED")
        self.assertTrue(self.compare(tape, dry=True)["flows"][0]["changed"])
        self.assertEqual(self.compare(tape)["flows"][0]["delivery_status"], "completed")
        self.assertFalse(self.compare(tape)["flows"][0]["changed"])

    def test_mixed(self):
        self.prepare()
        for name, options in [
            ("legacy", dict(version=1)),
            ("gitlab", dict(forge="gitlab")),
            ("migrated", dict(legacy_step="ci")),
            ("aborted", dict(step="aborted")),
            ("pending", dict(publication={"intent": "request"})),
        ]:
            self.state(name, **options)
        (self.state("bad") / store.STATE).write_text("{")
        (self.state("missing") / store.STATE.parent / "engine.lock").unlink()
        linked = self.state("link") / store.STATE
        linked.unlink()
        linked.symlink_to(self.wt / store.STATE)
        lock = self.state("unsafe") / store.STATE.parent / "engine.lock"
        lock.unlink()
        lock.symlink_to(self.wt / store.STATE.parent / "engine.lock")
        self.state("broken")
        busy = self.state("busy")
        os.chdir(busy)
        with store.lock():
            tape = self.github(pr="MERGED")
            args = tape[0][0].copy()
            args[3] = "1"
            result = self.compare([(args, {}, 1, "private diagnostic")] + tape, errors=True)
        self.assertEqual(len(result["flows"]), 1)
        self.assertCountEqual(
            [e["reason"] for e in result["errors"]],
            [
                "busy",
                "invalid_state",
                "missing_or_unsafe_lock",
                "missing_or_unsafe_lock",
                "invalid_worktree",
                "reconciliation_failed",
            ],
        )

    def test_invalid_approval_record(self):
        self.start()
        self.assertEqual(self.invoke(RUST, self.args(), self.github("FAILURE"))[0], 0)
        state = store.load(store.STATE)
        state["approvals"] = []
        store.persist(state)
        os.chdir(self.main)
        result = self.compare(self.github(), errors=True)
        self.assertEqual(result["errors"][0]["reason"], "reconciliation_failed")

    args = ci_contract.Flow.args
    invoke = ci_contract.Flow.invoke

    def test_multiple_publications(self):
        self.prepare()
        root = self.state("next")
        (root / store.STATE.parent / "plan.md").write_text("approved")
        # Give the second worktree its own flow, revision and owner.
        original = json.loads((self.wt / store.STATE).read_bytes())
        original.update(
            flow_id="other", worktree=str(root), branch="feature/next", session_id="other-owner"
        )
        original["before"]["branch"] = original["branch"]
        for row in original["journal"][1:]:
            row["evidence"]["flow_id"] = "other"
        original.pop("checksum")
        store.atomic(root / store.STATE, dict(original, checksum=store.digest(original)))
        tape = self.github() + self.github("PENDING")
        result = self.compare(tape)
        self.assertEqual(len(result["flows"]), 2)
        self.assertEqual({row["step"] for row in result["flows"]}, {"ci", "done"})

    def test_dry_run_no_files(self):
        self.prepare()
        busy = self.state("busy")
        missing = self.state("missing")
        (missing / store.STATE.parent / "engine.lock").unlink()
        with (busy / store.STATE.parent / "engine.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            before = self.files(self.root)
            self.compare(self.github(), errors=True, dry=True)
            after = self.files(self.root)
            for files in (before, after):
                files.pop(self.queue.relative_to(self.root), None)
            self.assertEqual(before, after)

    def test_shadow(self):
        self.prepare()
        for binary in (PY, RUST):
            proc = subprocess.run(
                [binary, "--shadow", "reconcile", "--all"], capture_output=True, timeout=10
            )
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(json.loads(proc.stderr)["reason"], "shadow_reconciliation_forbidden")


class Budget(Sandbox):
    init = test_budget.Budget.init
    usage = test_budget.Budget.usage
    args = test_budget.Budget.args
    test_rebind = test_budget.Budget.test_resume_requires_sessions_even_before_first_checkpoint
    test_main = test_budget.Budget.test_resume_new_metered_session_before_review_main
    test_missing = test_budget.Budget.test_tokens_resume_and_missing_data

    def setUp(self):
        super().setUp()
        self.data = self.wt / ".agents/deliver"
        self.data.mkdir(parents=True)
        (self.data / "plan.md").write_text("confirmed")
        self.config = self.data / "config.json"
        os.environ["CODEX_THREAD_ID"] = "root"

    def cmd(self, *args, error=None):
        if args[0] != "resume":
            return test_budget.Budget.cmd(self, *args, error=error)
        path = self.data / "state.json"
        before = path.read_bytes()

        def invoke(binary):
            out = json.loads(subprocess.check_output([binary, *args], cwd=self.wt, timeout=10))
            out["task_budget"]["used"].pop("seconds")
            return out, json.loads(path.read_bytes())

        expected = invoke(PY)
        path.write_bytes(before)
        actual = invoke(RUST)
        self.assertEqual(expected, actual)
        return actual[0]


class Local(Sandbox):
    def start(self, shadow=False):
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        self.prefix = ["--shadow"] if shadow else []
        self.path = store.SHADOW if shadow else store.STATE
        self.path.parent.mkdir(parents=True)
        (self.path.parent / "plan.md").write_text("confirmed")
        config = self.root / "config.json"
        config.write_text(json.dumps(dict(product=["product"], tests=["test.py"], test=["true"])))
        subprocess.check_output(
            [
                PY,
                *self.prefix,
                "init",
                "--host",
                "codex",
                "--route",
                "light",
                "--base",
                "main",
                "--config",
                config,
            ]
        )

    def test_shadow(self):
        self.start(True)
        before = self.path.read_bytes()
        os.environ["CODEX_SESSION_ID"] = "new"

        def call(binary):
            result = json.loads(subprocess.check_output([binary, "--shadow", "resume", "--compact"]))
            return result, store.load(self.path)

        expected = call(PY)
        self.path.write_bytes(before)
        actual = call(RUST)
        self.assertEqual(actual, expected)
        self.assertEqual(actual[1]["session_id"], "new")
        self.assertFalse(store.STATE.exists())
        self.assertFalse((self.path.parent / "progress.json").exists())

    def test_projections(self):
        self.start()
        state = store.load(self.path)
        progress = self.path.parent / "progress.json"
        metric = next((self.main / ".git/deliver-metrics").glob("*.json"))
        progress.unlink()
        metric.unlink()
        subprocess.check_output([RUST, "resume"])
        self.assertEqual(state, store.load(self.path))
        self.assertEqual(json.loads(progress.read_bytes()), store.progress(state))
        self.assertEqual(json.loads(metric.read_bytes()), measurement.project(state))
        self.assert_main_intact()

    def test_main_drift(self):
        self.start()
        os.environ["CODEX_THREAD_ID"] = "new"
        (self.main / "product").write_text("operator change")
        before = self.path.read_bytes()
        for binary in (PY, RUST):
            proc = subprocess.run([binary, "resume"], capture_output=True)
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(json.loads(proc.stderr)["reason"], "main_checkout_changed:product")
            self.assertEqual(self.path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
