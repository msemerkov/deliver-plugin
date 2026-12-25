"""Log retention and read-only watchdog scans in temporary linked worktrees."""

from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from context_contract import PY, RUST, Sandbox
import ci_contract
from deliver_engine import store


class Maintenance(Sandbox):
    start = ci_contract.Flow.start
    invoke = ci_contract.Flow.invoke
    github = ci_contract.Flow.github

    def setUp(self):
        super().setUp()
        self.start()
        os.environ["DELIVER_NOTIFY_DRY_RUN"] = "1"
        (self.tools / "bash").symlink_to(shutil.which("bash"))
        self.data = store.STATE.parent
        self.logs = self.data / "checks" / self.flow
        self.folder = self.logs / "0/1"
        self.folder.mkdir(parents=True)
        self.active = self.folder / "test.log"
        self.active.write_bytes(b"active\x00")
        self.update()

    def update(self, step="ci", days=31, live=True, enabled=True):
        s = store.load(store.STATE)
        s["config"]["notifications"] = enabled
        s["data_class"] = "live" if live else "fixture"
        if step in ("gate_a", "gate_spike", "gate_contract"):
            s.update(
                route={
                    "gate_a": "spec",
                    "gate_spike": "prototype-first",
                    "gate_contract": "contract-first",
                }[step],
                **{"class": "major"},
            )
        s["step"] = s["journal"][-1]["next_step"] = step
        s["journal"][-1]["at"] = (
            datetime.now(timezone.utc) - timedelta(days=days, seconds=4)
        ).isoformat()
        store.persist(s)

    def markers(self):
        return sorted(self.data.glob("notice-*"))

    def pair(self, args, tape=(), error=None):
        before = store.STATE.read_bytes()

        def run(binary):
            code, out = self.invoke(binary, args, tape)
            self.assertEqual(code, int(error is not None), out)
            if error:
                self.assertEqual(out["reason"], error)
            self.assertEqual(store.STATE.read_bytes(), before)
            self.assertEqual(self.active.read_bytes(), b"active\x00")
            return out, self.markers()

        old = self.markers()
        expected = run(PY)
        for marker in set(self.markers()) - set(old):
            marker.unlink()
        actual = run(RUST)
        self.assertEqual(expected, actual)
        return actual[0]

    def test_active(self):
        for name in ("test.json", "test.report", "rejected.json", "recheck.log"):
            (self.folder / name).write_bytes(b"evidence")
        before = self.files(self.logs)
        for step in ("ci", "blocked", "gate_b", "green", "review", "publish"):
            self.update(step)
            self.assertEqual(self.pair(["prune-logs"]), dict(removed=0, reason="active_flow"))

            self.assertEqual(self.files(self.logs), before)

    def test_invalid_end(self):
        self.update("aborted")
        for value in ("not-a-date", "2000-01-01T10:00:00"):
            s = store.load(store.STATE)
            s["journal"][-1]["at"] = value
            store.persist(s)
            before = store.STATE.read_bytes()
            for binary in (PY, RUST):
                code, out = self.invoke(binary, ["prune-logs"], [])
                self.assertEqual(code, 1)
                self.assertFalse(out["accepted"])
                self.assertEqual(store.STATE.read_bytes(), before)
                self.assertEqual(self.active.read_bytes(), b"active\x00")

    def test_no_drift(self):
        self.update("done")
        s = store.load(store.STATE)
        s.update(ci_status="success", pr_status="open", delivery_status="awaiting_merge")
        store.persist(s)
        result = self.pair(["watchdog"], self.github())
        flow = result["github"]["flows"][0]
        self.assertFalse(flow["discrepancy"])
        self.assertNotIn("emitted", flow)
        self.assertFalse(self.markers())

    def test_retention(self):
        for step in ("aborted", "done"):
            self.update(step, 29)
            self.assertEqual(
                self.pair(["prune-logs", "--compact"]), dict(removed=0, reason="retention_window")
            )

    def test_expired(self):
        other = self.logs.parent / "another/0/1"
        other.mkdir(parents=True)
        (other / "test.log").write_text("other")
        (self.logs / "1").symlink_to(other.parent.resolve())
        (self.folder.parent / "2").symlink_to(other.resolve())
        (self.folder / "build.log").symlink_to((other / "test.log").resolve())
        extra = self.logs / "old/1"
        extra.mkdir(parents=True)
        (extra / "test.log").touch()
        for name in ("notes.log", "test.txt", "rejected.log", "test.log.bak"):
            (self.folder / name).touch()
        os.mkfifo(self.folder / "coverage.report")
        for step, binary in (("aborted", PY), ("aborted", RUST), ("done", PY), ("done", RUST)):
            self.update(step, 30)
            before = store.STATE.read_bytes()
            owned = [
                "test.log",
                "test.json",
                "recheck.report",
                "coverage.log",
                "build.json",
                "rejected.json",
            ]
            for name in owned:
                (self.folder / name).touch()
            self.assertEqual(self.invoke(binary, ["prune-logs"], []), (0, {"removed": len(owned)}))
            self.assertEqual(self.invoke(binary, ["prune-logs"], []), (0, {"removed": 0}))
            self.assertEqual(store.STATE.read_bytes(), before)
            self.assertEqual(
                {p.name for p in self.folder.iterdir()},
                {
                    "notes.log",
                    "test.txt",
                    "rejected.log",
                    "test.log.bak",
                    "build.log",
                    "coverage.report",
                },
            )
            self.assertEqual((other / "test.log").read_text(), "other")
            self.assertTrue((extra / "test.log").exists())

    def test_shadow(self):
        self.pair(["--shadow", "prune-logs"], error="enforce_only")
        self.pair(["--shadow", "watchdog"], error="shadow_watchdog_forbidden")

    def test_thresholds(self):
        self.pair(["watchdog", "--minutes", "0"], error="invalid_stall_threshold")
        self.pair(["watchdog", "--interval", "9"], error="watchdog_interval_minimum_10_seconds")

    def test_local(self):
        args = ["watchdog", "--local-only", "--minutes=44640"]
        self.assertTrue(self.pair(args)["stalled"][0]["emitted"])
        self.assertFalse(self.pair(args)["stalled"][0]["emitted"])
        self.assertEqual(len(self.markers()), 1)

    def test_excluded(self):
        for options in [
            dict(days=0),
            dict(enabled=False),
            dict(live=False),
            *(
                dict(step=s)
                for s in (
                    "blocked",
                    "gate_a",
                    "gate_b",
                    "gate_contract",
                    "gate_spike",
                    "aborted",
                    "done",
                )
            ),
        ]:
            self.update(**options)
            self.assertEqual(self.pair(["watchdog", "--local-only"]), dict(stalled=[], errors=[]))

    def test_candidate(self):
        s = store.load(store.STATE)
        s["config"]["required_checks"] = []
        store.persist(s)
        result = self.pair(["watchdog"], self.github())
        flow = result["github"]["flows"][0]
        self.assertEqual(flow["remote_ci"], "confirming")
        self.assertEqual(flow["revision"], 2)
        self.assertTrue(flow["emitted"])
        self.assertEqual(len(self.markers()), 2)

    def test_drift(self):
        args = ["watchdog", "--compact"]
        for emitted in (True, False):
            flow = self.pair(args, self.github("FAILURE"))["github"]["flows"][0]
            self.assertTrue(flow["dry_run"])
            self.assertEqual(flow["emitted"], emitted)

    def test_busy(self):
        with (self.data / "engine.lock").open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.pair(["watchdog"])["github"]["errors"][0]["reason"], "busy")

    def test_locked_prune_reloads(self):
        for binary in (PY, RUST):
            self.update("aborted")
            with store.lock():
                child = subprocess.Popen(
                    [binary, "prune-logs"], stdout=subprocess.PIPE, stderr=subprocess.PIPE
                )
                self.addCleanup(self.stop, child)
                with self.assertRaises(subprocess.TimeoutExpired):
                    child.wait(timeout=0.4)
                self.update()
                before = store.STATE.read_bytes()
            stdout, stderr = child.communicate(timeout=10)
            self.assertEqual(child.returncode, 0, stderr)
            self.assertEqual(json.loads(stdout), {"removed": 0, "reason": "active_flow"})
            self.assertEqual(self.active.read_bytes(), b"active\x00")
            self.assertEqual(store.STATE.read_bytes(), before)

    def test_linked_root(self):
        self.update("done")
        moved = self.logs.with_name("active")
        self.logs.rename(moved)
        self.logs.symlink_to(moved.resolve())
        self.pair(["prune-logs"], error="symlink_path:" + str(self.logs))

    def test_custom_check(self):
        self.update("done")
        s = store.load(store.STATE)
        s["local_checks"] = [dict(id="quality", argv=["true"], required=True)]
        s.setdefault("repository_profile", {})["commands_digest"] = store.digest(s["local_checks"])
        store.persist(s)
        self.active.unlink()
        for binary in (PY, RUST):
            (self.folder / "quality.log").touch()
            self.assertEqual(self.invoke(binary, ["prune-logs"], []), (0, {"removed": 1}))
            self.assertFalse((self.folder / "quality.log").exists())

    def test_damaged_state(self):
        self.update("done")
        s = json.loads(store.STATE.read_bytes())
        s["checksum"] = "0" * 64
        store.STATE.write_text(json.dumps(s))
        self.pair(["prune-logs"], error="state_checksum_mismatch")
        result = self.pair(["watchdog"])
        self.assertEqual(result["errors"][0]["reason"], "invalid_or_unreadable_state")
        self.assertEqual(result["github"]["errors"][0]["reason"], "invalid_state")
        self.assertFalse(self.markers())

    def test_disabled_drift(self):
        for options in (dict(enabled=False), dict(live=False)):
            self.update(**options)
            result = self.pair(["watchdog"], self.github("PENDING"))
            self.assertFalse(result["github"]["flows"][0]["emitted"])
            self.assertFalse(self.markers())

    def test_failed_notice_retried(self):
        # Both implementations must release the claim if the receiver hangs.
        os.environ.pop("DELIVER_NOTIFY_DRY_RUN")
        receiver = self.tools / "osascript"
        receiver.write_text("#!/bin/sh\nexec /bin/sleep 6\n")
        receiver.chmod(0o700)
        args = ["watchdog", "--local-only"]
        self.assertFalse(self.pair(args)["stalled"][0]["emitted"])
        self.assertFalse(self.markers())
        receiver.write_text("#!/bin/sh\nexit 0\n")
        self.assertTrue(self.pair(args)["stalled"][0]["emitted"])

    def test_forge_error(self):
        tape = self.github("PENDING")
        tape[0][1]["headRefOid"] = "0" * 40
        result = self.pair(["watchdog"], tape)
        self.assertEqual(
            result["github"]["errors"], [dict(worktree=str(self.wt), reason="reconciliation_failed")]
        )
        self.assertEqual(len(self.markers()), 1)

    @staticmethod
    def stop(child):
        if child.poll() is None:
            child.kill()
        child.communicate()

    def test_interval_concurrent(self):
        before = store.STATE.read_bytes()
        children = []
        for binary in (PY, RUST):
            child = subprocess.Popen(
                [binary, "watchdog", "--local-only", "--interval", "10"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            self.addCleanup(self.stop, child)
            children.append(child)

        def read(child):
            self.assertTrue(select.select([child.stdout], [], [], 16)[0])
            return json.loads(child.stdout.readline())["stalled"][0]["emitted"]

        self.assertEqual(sorted(read(c) for c in children), [False, True])
        self.assertEqual([read(c) for c in children], [False, False])
        self.assertEqual(len(self.markers()), 1)
        self.assertEqual(store.STATE.read_bytes(), before)
        self.assertEqual(self.active.read_bytes(), b"active\x00")


if __name__ == "__main__":
    unittest.main()
