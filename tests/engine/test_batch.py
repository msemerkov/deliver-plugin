"""Repository-wide scans with a fake remote observer and real Git worktrees."""
import json
import os
from pathlib import Path
from unittest.mock import patch

from harness import Sandbox
from deliver_engine import batch, core, publish, store
from deliver_engine.workspace import DATA, checkout, digest, evidence


class Batch(Sandbox):
    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.main)

    def state(self, name, step="ci", **kw):
        root = self.wt if name == "demo" else self.root / name
        if root != self.wt:
            self.git("worktree", "add", "-b", "feature/" + name, str(root), cwd=self.main)
        (root / DATA).mkdir(parents=True)
        s = core.initial("light", "patch", "code-first", name)
        sha = self.git("rev-parse", "HEAD", cwd=root)
        s.update(version=2, mode="enforce", host="codex", main=str(self.main), worktree=str(root),
                 branch="feature/" + name, forge="github", step=step, mr_id="1", pushed_sha=sha,
                 session_id="original", config={}, journal=[], data_class="live", diff_base=sha,
                 snapshot="0"*64, spec_hash="1"*64, contract_hash="2"*64)
        s.update(kw)
        store.append(s, "case", digest(name), "init", "init", "engine")
        store.atomic(root / store.STATE, dict(s, checksum=digest(s)))
        (root / DATA / "engine.lock").touch()
        return root

    def fake_sync(self, state, dry_run, probe_only=False):
        if probe_only:
            self.assertTrue(dry_run)
        self.assertEqual(state["session_id"], "original")
        self.assertEqual(str(Path.cwd()), state["worktree"])
        self.assertEqual(state, store.load(store.STATE))
        if state["flow_id"] == "broken":
            raise ValueError("private diagnostic")
        if not dry_run:
            state["pr_status"] = "merged"
            store.persist(state)
        return dict(flow_id=state["flow_id"], changed=True, discrepancy=True)

    def test_isolated_failures_and_done(self):
        self.state("demo")
        self.state("done", "done")
        self.state("legacy", version=1)
        self.state("aborted", "aborted")
        self.state("gitlab", forge="gitlab")
        self.state("unfinished", "implement")
        doc = json.loads((self.root / "unfinished" / store.STATE).read_text())
        for key in ("mr_id", "pushed_sha", "checksum"):
            del doc[key]
        store.atomic(self.root / "unfinished" / store.STATE, dict(doc, checksum=digest(doc)))
        self.state("pending", "implement", publication={"intent": "push"})
        self.state("migrated", legacy_step="ci")
        self.state("broken")
        damaged = self.state("damaged")
        (damaged / store.STATE).write_text("{")
        with patch.object(batch.recovery, "sync", self.fake_sync):
            result = batch.reconcile_all()
        self.assertEqual(Path.cwd(), self.main)
        self.assertEqual({r["flow_id"] for r in result["flows"]}, {"demo", "done"})
        self.assertNotIn("private diagnostic", json.dumps(result))
        self.assertEqual(len(result["errors"]), 2)
        self.assertIn("invalid_state", {r["reason"] for r in result["errors"]})
        self.assertIn("reconciliation_failed", {r["reason"] for r in result["errors"]})
        published = json.loads((self.wt / store.STATE).read_text())
        self.assertEqual(published["pr_status"], "merged")
        self.assertEqual(published["session_id"], "original")
        self.assert_main_intact()

    def test_inspection_and_busy_lock(self):
        self.state("demo", "implement")
        busy = self.state("busy")
        missing = self.state("no-lock")
        (missing / DATA / "engine.lock").unlink()
        before = self.files(self.root)
        os.chdir(busy)
        with store.lock(), patch.object(batch.recovery, "sync", self.fake_sync):
            result = batch.reconcile_all(dry_run=True)
        self.assertEqual(Path.cwd(), busy)
        self.assertEqual(self.files(self.root), before)
        self.assertEqual([r["flow_id"] for r in result["flows"]], ["demo"])
        self.assertEqual({r["reason"] for r in result["errors"]}, {"busy", "missing_or_unsafe_lock"})

    def test_real_sync_only_changes_local_projections_once(self):
        root = self.state("demo")
        os.chdir(root)
        state = store.load(store.STATE)
        state.update(before=checkout("."), config={"specs": []}, data_class="fixture")
        proof = evidence(state, state["before"]["files"])
        state["journal"][0].update(type="published", step="publish",
                                   evidence=dict(proof, pushed_sha=state["pushed_sha"], mr_id="1"))
        state["ci_status"] = "canceled"
        store.persist(state)
        os.chdir(self.main)
        observed = dict(status="success", pr_status="merged", merged_at="2026-01-02T01:00:00Z")
        with patch.object(publish, "observe", return_value=observed):
            planned = batch.reconcile_all(dry_run=True)
            self.assertEqual(planned["errors"], [])
            self.assertTrue(planned["flows"][0]["discrepancy"])
            self.assertEqual(json.loads((root / store.STATE).read_text())["revision"], 0)
            applied = batch.reconcile_all()
            self.assertEqual(applied["flows"][0]["delivery_status"], "completed")
            repeated = batch.reconcile_all()
            self.assertFalse(repeated["flows"][0]["changed"])
            self.assertFalse(repeated["flows"][0]["discrepancy"])
        self.assertTrue(json.loads((root / DATA / "progress.json").read_text())["done"])
        self.assertEqual(json.loads((root / store.STATE).read_text())["revision"], 1)
        self.assert_main_intact()

    def test_detect_deduplicates_and_respects_opt_out(self):
        self.state("demo")
        self.state("silent", config={"notifications": False})
        self.state("test", data_class="fixture")
        os.environ["DELIVER_NOTIFY_DRY_RUN"] = "1"
        original = (self.wt / store.STATE).read_bytes()
        with patch.object(batch.recovery, "sync", self.fake_sync):
            first = batch.detect()
            second = batch.detect()
        self.assertEqual(first["errors"], [])
        self.assertEqual([r["flow_id"] for r in first["flows"] if r["emitted"]], ["demo"])
        self.assertFalse(any(r["emitted"] for r in second["flows"]))
        self.assertEqual((self.wt / store.STATE).read_bytes(), original)
