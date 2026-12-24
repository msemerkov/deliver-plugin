"""CLI and on-disk recovery, using real temporary Git checkouts."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch
import uuid

from harness import Sandbox
from deliver_engine import store
from deliver_engine.workspace import ROOT, guard

BIN = ROOT / "bin/deliver-engine"


class WriterScopes(unittest.TestCase):
    def test_conflict_at_each_writer_step(self):
        before = dict(head="main", index="same", files={"src/app.py": "original"})
        now = dict(before, files={"src/app.py": "edited"})
        for action in ("red", "tests", "implement"):
            for product in ("src", "src/app.py"):
                with self.subTest(action=action, product=product):
                    config = dict(product=[product], tests=["src"], specs=[])
                    with self.assertRaisesRegex(ValueError, "scope_conflict"):
                        guard(dict(before=before, config=config), now, action)

    def test_nested_and_sibling_paths(self):
        config = dict(product=["src", "tests-extra"], tests=["src/tests", "tests"], specs=[])
        before = dict(head="main", index="same", files={})
        state = dict(before=before, config=config)
        for action in ("red", "tests", "implement"):
            for path, test_only in [("src/app.py", False), ("tests-extra/app.py", False),
                                    ("src/tests/package.json", True), ("tests/go.sum", True)]:
                with self.subTest(action=action, path=path):
                    now = dict(before, files={path: "new"})
                    if test_only == (action in ("red", "tests")):
                        guard(state, now, action)
                    else:
                        with self.assertRaisesRegex(ValueError, "outside_scope"):
                            guard(state, now, action)


class CommandTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.data = self.wt / ".agents/deliver"
        self.data.mkdir(parents=True)
        self.state = self.data / "state.json"
        (self.data / "plan.md").write_text("confirmed plan")
        self.config = self.data / "config.json"
        self.cfg = dict(product=["product"], tests=["test.py"],
                        test=[sys.executable, "-B", "test.py"], expected_failure="broken")
        self.config.write_text(json.dumps(self.cfg))

    def cmd(self, *args, error=None):
        p = subprocess.run([BIN, *args], cwd=self.wt, capture_output=True, text=True)
        if error is not None:
            self.assertNotEqual(p.returncode, 0, args)
            self.assertIn(error, p.stderr)
            return
        self.assertEqual(p.returncode, 0, (args, p.stderr))
        return json.loads(p.stdout)

    def start(self, order="code-first", shadow=False, route="light", klass="patch"):
        return self.cmd(*(["--shadow"] if shadow else []), "init", "--config", self.config,
                        "--base", "main", "--forge", "github", "--route", route,
                        "--class", klass, "--order", order, "--host", "test")

    def args(self, state, kind=None):
        return ["event", kind or state["step"], "--flow", state["flow_id"], "--rev",
                str(state["revision"]), "--id", uuid.uuid4().hex]

    def advance(self, s):
        self.assertEqual(self.cmd("resume"), s)
        return self.cmd(*self.args(s))

    def reports(self, s, stale=False):
        for role, name in s["reports"].items():
            if role == "deliver-spec-linter":
                continue
            doc = dict(s["report_fields"], reviewer=role, verdict="NO_OBJECTIONS", issues=[])
            if stale:
                doc["revision"] -= 1
            (self.wt / name).write_text(json.dumps(doc))

    def light(self, order):
        s = self.start(order)
        test = self.wt / "test.py"
        if order == "tests-first":
            test.write_text('from pathlib import Path\nassert Path("product").read_text()=="fixed", "broken"')
            s = self.advance(s)
        (self.wt / "product").write_text("fixed")
        s = self.advance(s)
        if order == "code-first":
            test.write_text('from pathlib import Path\nassert Path("product").read_text()=="fixed"')
            s = self.advance(s)
        self.assertEqual(s["step"], "green")
        s = self.advance(s)
        self.assertEqual(s["step"], "review")
        self.cmd(*self.args(s), error="missing_or_invalid")
        self.reports(s, True)
        self.cmd(*self.args(s), error="stale_report")
        self.reports(s)
        path = self.wt / next(iter(s["reports"].values()))
        doc = json.loads(path.read_text())
        path.write_text(json.dumps(dict(doc, verdict="OBJECTIONS")))
        prior = self.state.read_bytes()
        self.cmd(*self.args(s), error="missing_or_invalid_report")
        self.assertEqual(self.state.read_bytes(), prior)
        path.write_text(json.dumps(doc))
        s = self.advance(s)
        self.assertEqual(s["step"], "gate_b")
        self.cmd(*self.args(s, "approve"), error="operator_terminal_required")
        self.cmd(*self.args(s, "published"), error="unexpected_event")
        self.assertEqual(s, self.cmd("resume"))
        self.assert_main_intact()
        return s

    def test_persistent_default_and_precedence(self):
        self.assertEqual(self.cmd("mode")["mode"], "legacy")
        self.cmd("set-default", "enforce")
        self.assertEqual(self.cmd("mode")["mode"], "enforce")
        os.environ["DELIVER_ENGINE"] = "legacy"
        self.assertEqual(self.cmd("mode")["mode"], "legacy")
        self.start()
        self.cmd("set-default", "legacy")
        self.assertEqual(self.cmd("mode")["mode"], "enforce")
        self.assert_main_intact()

    def test_patch(self):
        os.environ["DELIVER_ENGINE"] = "legacy"
        self.assertEqual(self.cmd("mode")["mode"], "legacy")
        s = self.light("code-first")
        self.assertEqual(self.cmd("mode")["mode"], "enforce")
        self.assertEqual(self.cmd("preflight"), s)
        (self.wt / "product").write_text("late change")
        result = self.cmd(*self.args(s, "invalidate"))
        self.assertEqual(result["step"], "green")
        self.assertEqual(result["gates"]["gate_b"], "pending")

    def test_regression_patch(self):
        self.light("tests-first")

    def test_validation_duplicate_race_and_read_only(self):
        s = self.start()
        time = self.state.stat().st_mtime_ns
        self.assertEqual(self.cmd("next"), s)
        self.assertEqual(self.cmd("status")["base"], "main")
        self.cmd(*self.args(s, "invented"), error="unexpected_event")
        self.assertEqual(time, self.state.stat().st_mtime_ns)
        args = [self.args(s), self.args(s)]
        procs = [subprocess.Popen([BIN, *a], cwd=self.wt, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE) for a in args]
        replies = [p.communicate() for p in procs]
        self.assertEqual(sorted(p.returncode for p in procs), [0, 1], replies)
        i = next(i for i, p in enumerate(procs) if not p.returncode)
        self.assertIn(b"stale_revision", replies[1-i][1])
        self.assertTrue(self.cmd(*args[i])["duplicate"])
        args[i][1] = "abort"
        self.cmd(*args[i], error="conflicting_event_id")
        self.assertEqual(self.cmd("next")["revision"], 1)

    def test_corruption_and_atomic_write(self):
        self.start()
        original = self.state.read_bytes()
        with patch("os.replace", side_effect=OSError("interruption")), self.assertRaises(OSError):
            store.atomic(self.state, {})
        self.assertEqual(original, self.state.read_bytes())
        d = json.loads(original)
        d["step"] = "publish"
        self.state.write_text(json.dumps(d))
        self.cmd("resume", error="checksum")
        self.state.write_text('{"version":99}')
        self.cmd("next", error="unsupported_state")

    def test_conflicting_writer_roots(self):
        for product, tests in [("src", "src"), ("src/app.py", "src"),
                               ("src/tests/helpers", "src/tests")]:
            self.cfg.update(product=["lib", product], tests=["unit", tests])
            self.config.write_text(json.dumps(self.cfg))
            self.cmd("init", "--config", self.config, "--base", "main", "--host", "test",
                     "--route", "light", error=f"scope_conflict:product={product},tests={tests}")
            self.assertFalse(self.state.exists())

    def test_legacy_broad_tests_scope(self):
        # 2.4 accepted a tester root containing an explicitly assigned product file.
        self.cfg.update(product=["src/app.py"], tests=["unit"], test=[sys.executable, "-B", "unit/test.py"])
        self.config.write_text(json.dumps(self.cfg))
        current = self.start("tests-first")
        state = self.cmd("status")
        state["config"]["tests"] = ["src"]
        with patch.object(store, "STATE", self.state):
            store.persist(state)
        before = self.state.read_bytes()
        conflict = "scope_conflict:product=src/app.py,tests=src"
        self.cmd("handoff", "--role", "tester", error=conflict)
        (self.wt / "src").mkdir()
        (self.wt / "src/app.py").write_text("changed by tester")
        self.cmd("git-check", error=conflict)
        self.cmd("run", "--flow", current["flow_id"], "--rev", "0", "--id", "red", error=conflict)
        self.cmd(*self.args(current), error=conflict)
        self.cmd(*self.args(current, "invalidate"), error=conflict)
        self.assertEqual(self.state.read_bytes(), before)
        self.assertEqual(self.cmd("next"), current)
        self.assert_main_intact()

    def test_nested_tests_and_dependency_files(self):
        self.cfg.update(product=["src", "package.json", "package-lock.json"],
                        tests=["src/tests", "src/test_app.py"])
        self.config.write_text(json.dumps(self.cfg))
        current = self.start()
        (self.wt / "src/tests").mkdir(parents=True)
        test = self.wt / "src/test_app.py"
        test.write_text("test")
        self.cmd(*self.args(current), error="outside_scope:src/test_app.py")
        test.unlink()
        for name in ("src/app.py", "src/tests_extra.py", "package.json", "package-lock.json"):
            (self.wt / name).write_text("product")
        current = self.cmd(*self.args(current))
        self.assertEqual(current["step"], "tests")
        for name in ("src/app.py", "package.json", "package-lock.json"):
            path = self.wt / name
            path.write_text("tester edit")
            self.cmd(*self.args(current), error="outside_scope:" + name)
            path.write_text("product")
        test.write_text("test")
        (self.wt / "src/tests/fixture").write_text("fixture")
        self.assertEqual(self.cmd(*self.args(current))["step"], "green")
        self.assert_main_intact()

    def test_scope_and_main(self):
        s = self.start()
        other = self.wt / "test.py"
        other.write_text("test")
        self.cmd(*self.args(s), error="outside_scope")
        other.unlink()
        (self.wt / "product").unlink()
        (self.wt / "product").symlink_to(self.main / "product")
        self.cmd(*self.args(s), error="outside_scope")
        self.assert_main_intact()
        (self.main / "product").write_text("additional unsaved work")
        self.cmd(*self.args(s), error="main_checkout_changed:product")
        self.assertEqual((self.main / "product").read_text(), "additional unsaved work")

    def test_legacy_migration(self):
        v1 = dict(version=1, route="light", branch="feature/demo", worktree=str(self.wt),
                  base="main", diff_base="main", current_step=7, current_step_name="implement",
                  cycles=dict(spec_review=0, code_review=1, green_loop=1), gates=dict(gate_b="waiting"))
        original = json.dumps(v1)
        self.state.write_text(original)
        args = ["migrate", "--config", self.config]
        self.cmd(*args, error="ambiguous")
        s = self.cmd(*args, "--from-step", "gate_b")
        self.assertEqual((s["legacy_step"], s["step"]), ("gate_b", "green"))
        self.assertEqual(s, self.cmd(*args))
        self.assertEqual((self.data / "state.v1.json").read_text(), original)

    def test_legacy_watch_and_rollback(self):
        sha = self.git("rev-parse", "HEAD")
        v1 = dict(version=1, route="light", branch="feature/demo", worktree=str(self.wt),
                  base="main", diff_base="main", current_step=8, mr_id="123", forge="github",
                  pushed_sha=sha, cycles=dict(spec_review=0, code_review=1, green_loop=1),
                  gates=dict(gate_b="approved"))
        self.state.write_text(json.dumps(v1))
        s = self.cmd("migrate", "--config", self.config)
        self.assertEqual(s["step"], "ci")
        os.environ["DELIVER_ENGINE"] = "legacy"
        self.assertEqual(self.cmd("mode")["mode"], "enforce")
        self.assertEqual(self.cmd("resume"), s)
        self.assertEqual(s["pushed_sha"], sha)
        self.cmd(*self.args(s, "published"), error="unexpected_event")

    def test_coverage_retry_limit_survives_resume(self):
        self.cfg["coverage"] = [sys.executable, "-c", "raise SystemExit(1)"]
        self.config.write_text(json.dumps(self.cfg))
        s = self.advance(self.start())
        (self.wt / "test.py").write_text("assert True")
        for attempt in range(3):
            self.assertEqual(s["step"], "tests")
            s = self.advance(s)
            self.assertEqual(s["step"], "green")
            s = self.advance(s)
            self.assertEqual(s["last_checks"]["test"]["exit"], 0)
            self.assertEqual(s["last_checks"]["coverage"]["exit"], 1)
            self.assertEqual(s["cycles"]["green_loop"], attempt + 1)
        self.assertEqual(self.cmd("resume")["reason"], "green_loop_limit")
        self.assertEqual(s["expected"], ["abort"])
        self.assert_main_intact()

    def test_scope_rename_and_branch(self):
        s = self.start()
        (self.wt / "product").rename(self.wt / "unexpected")
        self.cmd(*self.args(s), error="outside_scope:unexpected")
        self.git("branch", "-m", "different")
        self.cmd("preflight", error="wrong_worktree_or_branch")
        self.assertTrue((self.wt / "unexpected").is_file())
        self.assert_main_intact()

    def test_shadow(self):
        s = self.start(shadow=True)
        for step in ("implement", "tests", "green", "review", "gate_b", "publish", "ci"):
            self.assertEqual(s["step"], step)
            event = {"passed": True, "verdict": "NO_OBJECTIONS",
                     "reviewers": ["deliver-correctness-reviewer"], "mr_id": "1",
                     "pushed_sha": "a"*40, "sha": "a"*40, "status": "success"}
            if step == "implement":
                event["next_step"] = "gate_b"
            kind = {"gate_b": "approve", "publish": "published"}.get(step, step)
            s = self.cmd("--shadow", *self.args(s, kind), "--observed", json.dumps(event))
        self.assertEqual(s["step"], "done")
        self.assertEqual(s["divergences"], [dict(observed="gate_b", expected="tests", revision=1)])
        self.assertFalse(self.state.exists())
        self.assertFalse((self.data / "progress.json").exists())
        self.assert_main_intact()
