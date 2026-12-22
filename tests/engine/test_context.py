import json
import os
from pathlib import Path

from harness import Sandbox
from deliver_engine import context, core, store
from deliver_engine.workspace import DATA, checkout, evidence, identity


class Context(Sandbox):
    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        DATA.mkdir(parents=True)
        (DATA / "profile.md").write_text("private profile content")
        (DATA / "plan.md").write_text("only this flow")
        state = core.initial("light", "patch", "code-first", "demo")
        state.update(identity(), mode="enforce", version=2, session_id="test", host="test",
                     base="main", forge="github", diff_base=self.git("rev-parse", "HEAD"),
                     config=dict(product=["product"], tests=["test.py"], specs=[str(DATA / "plan.md")],
                                 test=["true", "hidden-argument"]), before=checkout("."),
                     main_before=checkout(self.main), journal=[])
        state.update(evidence(state, state["before"]["files"]))
        store.append(state, "init", "r", "init", "init", "engine")
        store.persist(state)
        self.s = store.load(store.STATE)

    def test_isolated_pointer_and_budget(self):
        before = store.STATE.read_bytes()
        brief = context.handoff(self.s, "implementer", budget=10, used=11)
        self.assertEqual(brief["fork_turns"], "none")
        self.assertEqual(brief["scope_paths"], [str(self.wt / "product")])
        self.assertTrue(brief["tests_readonly"])
        self.assertIn("context_budget_exceeded", brief["warnings"])
        self.assertEqual(brief["pointer"]["worktree"], str(self.wt))
        saved = Path(brief["pointer"]["handoff_path"])
        self.assertEqual(json.loads(saved.read_text()), brief)
        self.assertEqual(saved.stat().st_mode & 0o077, 0)
        for key in ("private profile content", "hidden-argument", "only this flow", "session_id"):
            self.assertNotIn(key, saved.read_text())
        self.assertEqual(before, store.STATE.read_bytes())
        self.assert_main_intact()

    def test_roles_and_stale_revision(self):
        with self.assertRaisesRegex(ValueError, "role_not_allowed"):
            context.handoff(self.s, "tester")
        updated = dict(self.s, step="review", journal=list(self.s["journal"]))
        store.append(updated, "impl", "request", "implement", "implement", "engine")
        store.persist(updated)
        with self.assertRaisesRegex(ValueError, "unbound"):
            context.handoff(self.s)
        brief = context.handoff(updated, "deliver-correctness-reviewer")
        self.assertEqual(brief["review_scope"], "combined")
        self.assertEqual(brief["report_fields"]["revision"], 1)
        self.assertTrue(brief["report_path"].endswith("demo-1-deliver-correctness-reviewer.json"))
        Path("product").write_text("drift")
        with self.assertRaisesRegex(ValueError, "outside_scope"):
            context.handoff(updated, "correctness-reviewer")

    def test_read_cache_isolation(self):
        def read(consumer, **kw):
            return context.read(self.s, consumer, ["product"], **kw)["files"][0]
        self.assertEqual(read("worker1")["text"], "initial")
        self.assertNotIn("text", read("worker1"))
        self.assertEqual(read("worker2")["text"], "initial")
        self.assertEqual(read("worker1", refresh=True)["text"], "initial")
        Path("product").write_text("new")
        self.assertEqual(read("worker1")["text"], "new")
        self.s["session_id"] = "fresh-session"
        store.persist(self.s)
        self.assertEqual(read("worker1")["text"], "new")
        self.s["flow_id"] = "fresh-flow"
        store.persist(self.s)
        self.assertEqual(read("worker1")["text"], "new")
        with self.assertRaisesRegex(ValueError, "outside_scope"):
            context.handoff(self.s, "implementer")

    def test_reject_unsafe_paths(self):
        Path("link").symlink_to(self.main / "product")
        Path(".env.local").write_text("secret")
        for path in (".agents/deliver/state.json", ".git", "../outside", "link", ".env.local",
                     str(self.wt / "product")):
            with self.subTest(path=path), self.assertRaises(ValueError):
                context.read(self.s, "test", [path])
        with self.assertRaisesRegex(ValueError, "invalid_context_request"):
            context.read(self.s, "", ["product"])
        with self.assertRaisesRegex(ValueError, "invalid_context_budget"):
            context.handoff(self.s, budget=0)
