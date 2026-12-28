"""Replay v1 intake on disposable worktrees and interrupt the test-only writer."""
import hashlib
import json
import os
from pathlib import Path
import sys
import subprocess
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_fixture import NATIVE, check_version, project
import intake_contract as intake
from context_contract import PY, RUST, Sandbox, answer
from deliver_engine import store

BACKUP = Path(".agents/deliver/state.v1.json")


class Legacy(Sandbox):
    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        self.data = BACKUP.parent
        self.data.mkdir(parents=True)
        (self.data / "plan.md").write_text("approved")
        self.config = self.data / "config.json"
        self.config.write_text(json.dumps(dict(product=["product"], tests=["test.py"],
            contracts=["api"], expected_failure="failure",
            **(project() if NATIVE else dict(test=["python3", "test.py"])))))
        self.args = ("migrate", "--config", str(self.config))
        self.metrics = self.main / ".git/deliver-metrics"
        self.old = dict(version=1, route="light", branch="feature/demo", worktree=str(self.wt),
                        base="main", current_step=6, current_step_name="code review",
                        cycles=dict(spec_review=0, code_review=1, green_loop=2),
                        gates=dict(gate_b="waiting"), note="исходник 🦀")
        self.write()
        Path("product").write_text("unfinished work")
        Path(".deliver.yaml").write_text("invalid: profile")

    def write(self, **kw):
        raw = json.dumps({**self.old, **kw}, ensure_ascii=False, indent=3).replace("\n", "\r\n")
        self.original = (raw+"  \r\n").encode()
        store.STATE.write_bytes(self.original)

    def rejected(self, *extra):
        args = (*self.args, *extra)
        expected = answer(self, PY, self.wt, args)
        self.assertEqual(expected[0], 1, expected)
        self.assertEqual(answer(self, RUST, self.wt, args), expected)
        self.assertEqual(store.STATE.read_bytes(), self.original)


class Migration(Legacy):
    def compare(self, *extra):
        args = (*self.args, *extra)
        def collect(binary):
            code, result = answer(self, binary, self.wt, args)
            self.assertEqual(code, 0, result)
            state = store.load(store.STATE)
            self.assertEqual(BACKUP.read_bytes(), self.original)
            self.assertEqual(state["cycles"], self.old["cycles"])
            self.assertEqual(state["revision"], 0)
            flow = state.pop("flow_id")
            self.assertEqual(result.pop("flow_id"), flow)
            at = state["journal"][0].pop("at").replace("Z", "+00:00")
            metric = self.metrics / (hashlib.sha256(flow.encode()).hexdigest()+".json")
            row = json.loads(metric.read_bytes())
            check_version(self, binary == RUST, state, result, row)
            for key in ("started", "updated"):
                self.assertEqual(row.pop(key), at)
            return result, state, row, (self.data/"progress.json").read_bytes()
        expected = collect(PY)
        store.STATE.write_bytes(self.original)
        for file in [BACKUP, self.data/"progress.json", self.data/"fingerprints.bin"]:
            file.unlink()
        actual = collect(RUST)
        self.assertEqual(expected, actual)
        self.assertEqual(BACKUP.stat().st_mode & 0o777, 0o600)
        before = store.STATE.read_bytes()
        self.assertEqual(answer(self, PY, self.wt, self.args), answer(self, RUST, self.wt, self.args))
        self.assertEqual(store.STATE.read_bytes(), before)
        self.assertEqual(Path("product").read_text(), "unfinished work")
        self.assert_main_intact()
        return actual[1]

    def test_ambiguous_source_not_migrated(self):
        original = b'{"version":2,' + self.original[1:]
        store.STATE.write_bytes(original)
        code, result = answer(self, RUST, self.wt, self.args)
        self.assertEqual((code, result.get("reason")), (1, "invalid_json"))
        self.assertEqual(store.STATE.read_bytes(), original)
        self.assertFalse(BACKUP.exists())

    def test_review(self):
        self.assertEqual(self.compare()["step"], "green")

    def test_override(self):
        self.write(current_step_name="implement")
        self.rejected()
        self.assertEqual(self.compare("--from-step", "gate_b", "--compact")["legacy_step"], "gate_b")

    def test_spec(self):
        self.write(route="spec", **{"class":"minor"}, current_step_name=None)
        self.assertEqual(self.compare("--route", "light", "--class", "patch")["step"], "spec")

    def test_contract(self):
        self.write(route="contract-first", current_step_name=None)
        self.assertEqual(self.compare("--class", "major")["step"], "contract")

    def test_prototype(self):
        self.write(route="prototype-first", current_step_name=None)
        self.assertEqual(self.compare("--class", "minor")["step"], "spike")

    def test_tests_first(self):
        self.write(spec_order="tests-first", current_step=3, current_step_name="tests (red)")
        self.assertEqual(self.compare()["step"], "red")

    def test_ci(self):
        self.write(current_step=8, current_step_name="mr", mr_id=123, forge="github",
                   pushed_sha=self.git("rev-parse","HEAD"), gates={"gate_b":"approved"})
        self.assertEqual(self.compare()["step"], "ci")

    def test_rejections(self):
        for change in [dict(current_step=0), dict(current_step=True), dict(current_step=99),
                       dict(branch="wrong"), dict(worktree=str(self.main)),
                       dict(cycles=dict(self.old["cycles"],code_review=-1)),
                       dict(mr_id="1"), dict(spec_order="tests-first"),
                       dict(route="prototype-first", **{"class":"minor"},
                            current_step=4, current_step_name="spike")]:
            with self.subTest(change=change):
                self.write(**change)
                self.rejected()
        self.write()
        for step in ["publish", "worktree", "unknown", "ci"]:
            self.rejected("--from-step", step)
        self.assertFalse(BACKUP.exists())

    def test_conflict(self):
        BACKUP.write_bytes(b"partial")
        self.rejected()
        self.assertEqual(BACKUP.read_bytes(), b"partial")
        BACKUP.unlink()
        BACKUP.symlink_to("state.json")
        self.rejected()
        self.assertTrue(BACKUP.is_symlink())

    def test_same_backup(self):
        BACKUP.write_bytes(self.original)
        inode = BACKUP.stat().st_ino
        self.assertEqual(answer(self, RUST, self.wt, self.args)[0], 0)
        self.assertEqual(BACKUP.stat().st_ino, inode)
        self.assertEqual(BACKUP.read_bytes(), self.original)

    def test_concurrent_migration(self):
        with subprocess.Popen([RUST, *self.args], stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            other = answer(self, PY, self.wt, self.args)
            out, err = proc.communicate(timeout=15)
        self.assertEqual(proc.returncode, 0, err)
        self.assertEqual(other, (0, json.loads(out)))
        self.assertEqual(BACKUP.read_bytes(), self.original)
        self.assertEqual(len(list(self.metrics.glob("*.json"))), 1)

    def test_native_v2(self):
        store.STATE.unlink()
        Path(".deliver.yaml").unlink()
        Path("product").write_text("initial")
        code, result = answer(self, PY, self.wt, ("init", "--config", str(self.config),
                                                  "--base", "main", "--route", "light"))
        self.assertEqual(code, 0, result)
        self.original = store.STATE.read_bytes()
        self.rejected()
        self.assertFalse(BACKUP.exists())

    def test_shadow(self):
        args = ("--shadow", *self.args)
        self.assertEqual(answer(self, PY, self.wt, args), answer(self, RUST, self.wt, args))
        self.assertEqual(store.STATE.read_bytes(), self.original)
        self.assertFalse(store.SHADOW.exists())


class Interrupted(Legacy):
    kill = intake.Recovery.kill

    @classmethod
    def setUpClass(cls):
        cls.binary = intake.crash_binary()

    def restart(self):
        code, result = answer(self, RUST, self.wt, self.args)
        self.assertEqual(code, 0, result)
        self.assertEqual(store.load(store.STATE)["flow_id"], result["flow_id"])
        self.assertEqual(BACKUP.read_bytes(), self.original)
        self.assertEqual(len(list(self.metrics.glob("*.json"))), 1)
        self.assertEqual(json.loads((self.data/"progress.json").read_bytes()),
                         store.progress(store.load(store.STATE)))
        self.assertEqual(answer(self, PY, self.wt, self.args), (0, result))
        self.assert_main_intact()

    def external_edit(self, path, reason):
        intake.edit_before_commit(self, self.args, reason, lambda: path.write_bytes(b"external edit"))
        self.assertEqual(path.read_bytes(), b"external edit")
        other = BACKUP if path == store.STATE else store.STATE
        self.assertEqual(other.read_bytes(), self.original)
        self.assertFalse(self.metrics.exists())

    def test_external_state_edit(self):
        self.external_edit(store.STATE, "legacy_state_changed")

    def test_external_backup_edit(self):
        self.external_edit(BACKUP, "legacy_backup_conflict")

    def test_partial_backup(self):
        for phase in ["partial", "synced"]:
            self.kill(BACKUP, phase, self.args)
            self.assertEqual(store.STATE.read_bytes(), self.original)
            self.assertFalse(BACKUP.exists())
        self.restart()

    def test_backup_published(self):
        self.kill(BACKUP, "linked", self.args)
        self.assertEqual(store.STATE.read_bytes(), self.original)
        self.assertEqual(BACKUP.read_bytes(), self.original)
        self.restart()

    def test_partial_state(self):
        for phase in ["partial", "synced"]:
            self.kill(store.STATE, phase, self.args)
            self.assertEqual(store.STATE.read_bytes(), self.original)
            self.assertEqual(BACKUP.read_bytes(), self.original)
        self.restart()

    def test_committed(self):
        self.kill(store.STATE, "renamed", self.args)
        before = store.STATE.read_bytes()
        self.restart()
        self.assertEqual(store.STATE.read_bytes(), before)

    def test_between_projections(self):
        self.kill(self.data / "progress.json", "committed", self.args)
        before = store.STATE.read_bytes()
        self.restart()
        self.assertEqual(store.STATE.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
