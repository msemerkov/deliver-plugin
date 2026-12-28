"""Replay CLI notifications with isolated desktop recorders."""

import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_fixture import usage
from context_contract import PY, ROOT, RUST, Sandbox
import ci_contract
import maintenance_contract
from deliver_engine import store


class Alerts(Sandbox):
    start = ci_contract.Flow.start
    args = ci_contract.Flow.args
    invoke = ci_contract.Flow.invoke
    github = ci_contract.Flow.github
    update = maintenance_contract.Maintenance.update
    markers = maintenance_contract.Maintenance.markers

    def setUp(self):
        super().setUp()
        self.start()
        self.data = store.STATE.parent
        self.update()
        self.log = self.tools / "messages"
        os.environ["MESSAGES"] = str(self.log)
        self.recorder("osascript")

    def recorder(self, tool):
        path = self.tools / tool
        path.write_text(
            "#!"
            + sys.executable
            + """ -I
import json, os, sys
with open(os.environ['MESSAGES'], 'a') as f:
    print(json.dumps(sys.argv[1:]), file=f)
print("private diagnostics", file=sys.stderr)
sys.exit(1)
"""
        )
        path.chmod(0o700)

    def messages(self):
        return (
            [json.loads(line) for line in self.log.read_text().splitlines()]
            if self.log.exists()
            else []
        )

    def compare(self, args, tape, events, code=0):
        before = store.STATE.read_bytes()

        def run(binary):
            status, out = self.invoke(binary, args, tape)
            self.assertEqual(status, code, out)
            s = store.load(store.STATE)
            expected = sorted(
                "notice-" + store.digest([self.flow, s["revision"], e]) for e in events
            )
            self.assertEqual([p.name for p in self.markers()], expected)
            self.assertEqual(len(self.messages()), len(events))
            return out, self.messages()

        expected = run(PY)
        for marker in self.markers():
            marker.unlink()
        self.log.unlink(missing_ok=True)
        store.STATE.write_bytes(before)
        actual = run(RUST)
        self.assertEqual(actual, expected)
        return actual[0]

    def test_completed(self):
        self.compare(self.args(), self.github(), ["completed"])
        self.assertEqual(self.invoke(RUST, ["resume"], [])[0], 0)
        self.assertEqual(len(self.messages()), 1)

    def test_failure(self):
        self.compare(self.args(True), self.github("FAILURE"), ["engine-error"])

    def test_repeated_failure(self):
        s = store.load(store.STATE)
        s["journal"][-1]["reason"] = "failed"
        store.persist(s)
        self.compare(self.args(), self.github("FAILURE"), [])

    def test_ship_error(self):
        self.compare(["ship", "--flow", self.flow, "--rev", "0"], [], ["engine-error"], 1)

    def test_watchdog(self):
        self.compare(["watchdog"], self.github("PENDING"), ["stalled", "drift"])

    def test_errors(self):
        args = self.args()
        args[args.index("--rev") + 1] = "0"
        self.compare(args, [], ["engine-error"], 1)
        self.assertEqual(self.invoke(RUST, args, [])[0], 1)
        self.assertEqual(len(self.messages()), 1)

    def test_long_branch(self):
        branch = "feature/" + "я" * 85
        s = store.load(store.STATE)
        self.git("branch", "-m", branch)
        s["branch"] = branch
        store.persist(s)
        self.compare(["ship", "--flow", self.flow, "--rev", "0"], [], ["engine-error"], 1)
        message = self.messages()[0][-2]
        self.assertIn("[" + branch[:80] + "]", message)
        self.assertNotIn(branch, message)

    def test_spawn_failure_keeps_commit(self):
        receiver = self.tools / "osascript"
        receiver.write_text("#!/nonexistent/desktop\n")
        code, result = self.invoke(RUST, self.args(), self.github())
        self.assertEqual((code, result["step"]), (0, "done"))
        self.assertEqual(store.load(store.STATE)["step"], "done")
        self.assertFalse(self.markers())
        self.recorder("osascript")
        self.assertEqual(self.invoke(RUST, ["resume"], [])[0], 0)
        self.assertEqual(len(self.markers()), 1)
        self.assertEqual(len(self.messages()), 1)

    def test_silent(self):
        for options in [dict(live=False), dict(enabled=False)]:
            self.update(**options)
            self.compare(self.args(), self.github(), [])
        self.update()
        self.compare(self.args(True), self.github("PENDING"), [])
        for args in [["--shadow", "resume"], ["sync-ci", "--bad"]]:
            self.assertEqual(self.invoke(RUST, args, [])[0], 1)
        self.assertFalse(self.markers())

    def test_helper(self):
        for event in [
            "completed",
            "engine-error",
            "stalled",
            "drift",
            "gate-a",
            "gate-b",
            "cycle-limit",
            "pipeline-failed",
            "bad",
            "",
        ]:
            for args in [[event], [event, "ветка", "тест" * 80]]:
                env = dict(
                    os.environ, DELIVER_NOTIFY_DRY_RUN="1", PATH=str(self.tools), LC_ALL="C.UTF-8"
                )

                def result(cmd):
                    p = subprocess.run([*cmd, *args], capture_output=True, env=env, timeout=10)
                    return p.returncode, p.stdout, usage(p.stderr, "notify-gate") if cmd[0] == "/bin/bash" else p.stderr

                self.assertEqual(
                    result([RUST, "notify-gate"]),
                    result(["/bin/bash", ROOT / "bin/notify-gate.sh"]),
                )
        self.assertFalse(self.messages())

    def test_desktop(self):
        self.recorder("notify-send")
        args = [RUST, "notify-gate", "stalled", "$(touch BAD)"]
        for tool in ["osascript", "notify-send", None]:
            p = subprocess.run(
                args, capture_output=True, env=dict(os.environ, PATH=str(self.tools)), timeout=10
            )
            self.assertEqual((p.returncode, p.stderr), (0, b""))
            self.assertIn(b"$(touch BAD)", p.stdout)
            self.assertFalse(Path("BAD").exists())
            if tool:
                (self.tools / tool).unlink()
        apple, linux = self.messages()
        self.assertEqual(apple[-3:], ["--", linux[1], linux[0]])


if __name__ == "__main__":
    unittest.main()
