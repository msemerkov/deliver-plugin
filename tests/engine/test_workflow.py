"""Workflow API and CLI share the v2 journal, including request hashes."""
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

from harness import Sandbox
from deliver_engine import actions, intake, store, workflow
from deliver_engine.workspace import DATA, ROOT, digest

BIN = ROOT / "bin/deliver-engine"


class Workflow(Sandbox):
    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        DATA.mkdir(parents=True)
        (DATA / "plan.md").write_text("approved fixture")
        self.config = str(DATA / "config.json")
        Path(self.config).write_text(json.dumps(dict(product=["product"], tests=["test.py"], test=["true"])))

    def start(self):
        with patch("argparse.ArgumentParser.parse_args", side_effect=AssertionError("unexpected CLI")):
            return workflow.initialize(intake.Start(config=self.config, route="light", base="main", host="test"))

    def test_replay_across_entry_points(self):
        state = self.start()
        init = dict(command="init", shadow=False, config=self.config, route="light", klass=None,
                    order="code-first", base="main", diff_base=None, host="test", data_class="live", forge=None)
        self.assertEqual(store.load(store.STATE)["journal"][0]["request"], digest(init))
        Path("product").write_text("fixed")
        flow = state["flow_id"]
        result = workflow.event(actions.Event(flow, 0, "first", "implement"))
        args = [BIN, "event", "implement", "--flow", flow, "--rev", "0", "--id", "first"]
        replay = json.loads(subprocess.check_output(args))
        self.assertEqual(replay, dict(result, duplicate=True))
        expected = dict(command="event", shadow=False, flow=flow, rev=0, id="first",
                        type="implement", observed=None, mr_id=None)
        self.assertEqual(store.load(store.STATE)["journal"][-1]["request"], digest(expected))
        Path("test.py").write_text("pass")
        subprocess.check_call([BIN, "--compact", "event", "tests", "--flow", flow,
                               "--rev", "1", "--id", "second"], stdout=subprocess.DEVNULL)
        before = store.STATE.read_bytes()
        self.assertTrue(workflow.event(actions.Event(flow, 1, "second", "tests"))["duplicate"])
        with self.assertRaisesRegex(ValueError, "conflicting_event_id"):
            workflow.event(actions.Event(flow, 1, "second", "abort"))
        self.assertEqual(store.STATE.read_bytes(), before)
        self.assertEqual(workflow.resume()["revision"], 2)
        self.assert_main_intact()

    def test_migration_replayed_by_cli(self):
        old = dict(version=1, route="light", branch="feature/demo", worktree=str(self.wt),
                   base="main", current_step=7, cycles=dict(spec_review=0, code_review=1, green_loop=1))
        original = json.dumps(old).encode()
        store.STATE.write_bytes(original)
        state = workflow.initialize(intake.Migration(config=self.config, from_step="gate_b"))
        self.assertEqual((state["legacy_step"], state["step"]), ("gate_b", "green"))
        expected = dict(command="migrate", shadow=False, config=self.config, route=None, klass=None,
                        order="code-first", base=None, diff_base=None, host="unknown", data_class="live",
                        forge=None, from_step="gate_b")
        self.assertEqual(store.load(store.STATE)["journal"][0]["request"], digest(expected))
        self.assertEqual(json.loads(subprocess.check_output([BIN, "migrate", "--config", self.config])), state)
        self.assertEqual((DATA / "state.v1.json").read_bytes(), original)

    def test_shadow_isolation_and_enforce_rejection(self):
        start = self.start()
        with self.assertRaisesRegex(ValueError, "observation_in_enforce"):
            workflow.event(actions.Event(start["flow_id"], 0, "fake", "implement", observed="{}"))
        original = store.STATE.read_bytes()
        shadow = workflow.initialize(intake.Start(config=self.config, base="main", route="light", shadow=True))
        workflow.event(actions.Event(shadow["flow_id"], 0, "sim", "implement",
                                     shadow=True, observed='{"next_step":"green"}'))
        self.assertEqual(store.load(store.SHADOW)["divergences"],
                         [dict(revision=1, observed="green", expected="tests")])
        self.assertEqual(store.STATE.read_bytes(), original)

    def test_resume_rebuilds_projection_after_interruption(self):
        start = self.start()
        Path("product").write_text("fixed")
        request = actions.Event(start["flow_id"], 0, "once", "implement")
        with patch.object(store, "project", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                workflow.event(request)
        self.assertEqual(store.load(store.STATE)["revision"], 1)
        self.assertEqual(json.loads(subprocess.check_output([BIN, "resume"]))["step"], "tests")
        self.assertEqual(json.loads((DATA / "progress.json").read_text())["note"], "tests")
        self.assertTrue(workflow.event(request)["duplicate"])
        self.assertEqual(len(store.load(store.STATE)["journal"]), 2)

    def test_interruption_at_each_commit_barrier(self):
        import stat
        start = self.start()
        Path("product").write_text("fixed")
        request = actions.Event(start["flow_id"], 0, "barriers", "implement")
        sync, replace = os.fsync, os.replace
        sequence = ["file", "state.json", "directory", "file", "progress.json", "directory", "file", "metrics"]
        original = store.STATE.read_bytes()
        for barrier in (0, 2, 3, 5, 6):
            with self.subTest(barrier=barrier):
                events = []

                def fail_at(fd):
                    events.append("directory" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
                    if len(events) == barrier + 1:
                        raise OSError("sync interrupted")
                    sync(fd)

                def rename(src, dst):
                    name = Path(dst).name
                    events.append(name if name in ("progress.json", "state.json") else "metrics")
                    replace(src, dst)

                with patch.object(os, "fsync", fail_at), patch.object(os, "replace", rename):
                    with self.assertRaisesRegex(OSError, "sync interrupted"):
                        workflow.event(request)
                self.assertEqual(events, sequence[:barrier + 1])
                self.assertFalse(list(DATA.glob(".deliver-*")))
                if not barrier:
                    self.assertEqual(store.STATE.read_bytes(), original)
                else:
                    # Directory sync may fail after replace. Check what is visible
                    # to a new reader, without assuming power-loss durability.
                    self.assertEqual(store.load(store.STATE)["revision"], 1)
                    self.assertTrue(workflow.event(request)["duplicate"])
                    self.assertEqual(len(store.load(store.STATE)["journal"]), 2)
                    self.assertEqual(json.loads((DATA / "progress.json").read_text())["note"], "tests")
                    # Restore the same pre-event fixture for the next injection.
                    store.STATE.write_bytes(original)
                    store.project(store.load(store.STATE))
