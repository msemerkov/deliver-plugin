"""Differential replay. Only Python prepares states and drives transitions."""
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT, READER = map(lambda arg: Path(arg).resolve(strict=True), sys.argv[1:3])
os.environ.pop("DELIVER_TEST_CLI", None)
sys.path.insert(0, str(ROOT / "tests/engine"))
import test_cli_contract as contract
import test_routes_cli as routes
from deliver_engine import instructions, workspace

counts = Counter()
FULL_NEXT = "--full-next" in sys.argv[3:]


class Compare:
    inventory = contract.CliContract.inventory

    def rust(self, *args, error=None):
        before = self.inventory()
        result = subprocess.run([READER, *args], cwd=self.wt, capture_output=True,
                                text=True, stdin=subprocess.DEVNULL, timeout=30)
        after = self.inventory()
        self.assertEqual([str(p) for p in before.keys() | after.keys()
                          if before.get(p) != after.get(p)], [], args)
        self.assertEqual(result.returncode, int(error is not None), (args, result.stderr))
        if error is not None:
            self.assertEqual(result.stdout, "")
            self.assertEqual(json.loads(result.stderr), {"accepted": False, "reason": error})
            counts[error] += 1
            return
        self.assertEqual(result.stderr, "")
        counts[" ".join(str(a) for a in args if a not in ("--plugin-root", ROOT))] += 1
        return json.loads(result.stdout)

    def verify(self, s, *prefix):
        keys = ("version", "mode", "flow_id", "revision", "step")
        self.assertEqual(self.rust(*prefix, "validate-state"), {k: s[k] for k in keys})

    def compare_next(self, answer, *prefix):
        self.assertEqual(self.rust(*prefix, "next", "--plugin-root", ROOT), answer)

    def snapshots(self):
        files = workspace.checkout(str(self.wt))["files"]
        expected = dict(snapshot=contract.canonical_hash(files), count=len(files))
        self.assertEqual(self.rust("snapshot"), expected)
        self.assertEqual(self.rust("snapshot", "--inspect"), expected)
        return expected["snapshot"]


class Contract(Compare, contract.CliContract):
    # The six original #101 cases run unchanged. Observe the reader alongside the
    # supported operations. Never route Python's init/event/preflight to Rust.
    def read(self, *args, reason=None):
        reply = super().read(*args, reason=reason)
        if args == ("next",):
            if reason:
                self.rust("next", error=reason)
            else:
                self.compare_next(reply)
        elif args == ("status",):
            if reason:
                self.rust("validate-state", error=reason)
            else:
                self.verify(reply)
                self.snapshots()
        elif args == ("git-check",):
            self.snapshots()
        elif args == ("preflight",):
            if reason and reason.startswith("[Errno 2]"):
                self.rust("validate-state", error=reason)
            else:
                s = json.loads((self.data / "state.json").read_text())
                self.verify(s)
                self.assertEqual(self.snapshots() != s["snapshot"], reason == "stale_snapshot")
                if FULL_NEXT:
                    self.compare_next(self.invoke("next"))
                else:
                    self.rust("next", error="unsupported_publication_step")
        return reply


class Major(Compare, routes.MajorRoutes):
    def invoke(self, *args, error=None):
        result = super().invoke(*args, error=error)
        if error is None and args[0] in ("init", "event"):
            self.verify(super().invoke("status"))
            self.snapshots()
            if not FULL_NEXT and result["step"] in ("gate_b", "publish"):
                self.rust("next", error="unsupported_publication_step")
            else:
                self.compare_next(super().invoke("next"))
                if result.get("matrix", {}).get("status") == "current":
                    path = self.wt / "contract.txt"
                    original = path.read_bytes()
                    path.write_text("changed interface")
                    stale = super().invoke("next")
                    self.assertEqual(stale["matrix"]["status"], "stale")
                    self.compare_next(stale)
                    path.write_bytes(original)
        return result


class Boundaries(Compare, contract.ChatFixture):
    invoke = contract.CliContract.invoke
    start = contract.CliContract.start

    def test_only_read_commands(self):
        self.start()
        for cmd in ("init", "approve", "event", "ship", "publish", "resume", "run", "sync-chat"):
            # The original reader must reject bare resume. The writer supports
            # it, so exercise its invalid invocation here and replay valid calls
            # with state and projection comparisons in recovery_contract.py.
            if cmd == "sync-chat" and "--with-sync-chat" in sys.argv[3:]:
                self.rust(cmd, error="no_bound_chat_decision")
                self.rust(cmd, "--invalid", error="unsupported_command")
            elif cmd == "resume" and "--with-resume" in sys.argv[3:]:
                self.rust(cmd, "--invalid", error="unsupported_command")
            else:
                self.rust(cmd, error="unsupported_command")
        self.rust("next", "publish", error="unsupported_command")

    def test_snapshot_and_cache(self):
        self.start()
        cache = self.data / "fingerprints.bin"
        self.assertTrue(cache.is_file())
        initial = self.snapshots()
        (self.wt / "product").write_text("changed")
        self.assertNotEqual(initial, self.snapshots())
        (self.wt / "product").chmod(0o755)
        self.git("add", "product")
        odd = self.wt / 'имя\t"😀\n'
        odd.write_bytes(bytes(range(256)))
        (self.wt / "link").symlink_to("missing")
        expected = self.snapshots()
        cache.write_bytes(b"damaged")
        self.assertEqual(expected, self.snapshots())
        (self.wt / "product").unlink()
        self.assertNotEqual(expected, self.snapshots())
        (self.main / "product").write_text("later edit")
        self.rust("snapshot", "--inspect", error="main_checkout_changed:product")

    def test_validation(self):
        self.start()
        path = self.data / "state.json"
        s = json.loads(path.read_text())
        del s["checksum"]
        s["notes"] = ["русский текст", "🧪", "\x7f", 0.00001, 1e-8, -0.0, 1e16]
        def save(doc):
            path.write_text(json.dumps(dict(doc, checksum=contract.canonical_hash(doc))))
        save(s)
        self.verify(self.invoke("status"))
        for changes, reason in [
            (dict(snapshot=""), "invalid_binding"),
            (dict(mr_id="a"), "invalid_publication"),
            (dict(repository_profile={"commands_digest": "bad"}), "unconfirmed_local_checks"),
            (dict(route="unknown"), "invalid_route"),
            (dict(spec_order="bad"), "invalid_order"),
            ({"class":"major"}, "incompatible_route"),
            (dict(branch="other"), "wrong_worktree_or_branch"),
            (dict(mode="shadow"), "wrong_mode"),
            (dict(revision=1, journal=s["journal"]*2), "invalid_journal"),
            (dict(step="ci",journal=[dict(s["journal"][0],next_step="ci")]), "missing_publication"),
            (dict(step="publish",journal=[dict(s["journal"][0],next_step="publish")]), "gate_b_required"),
        ]:
            with self.subTest(reason=reason):
                save(dict(s, **changes))
                self.invoke("next", reason=reason)
                for command in ("next", "validate-state"):
                    self.rust(command, error=reason)
        path.rename(self.data / "saved")
        path.symlink_to("saved")
        self.rust("next", error="unsafe_state_file")

    def test_shadow(self):
        path = self.data / "config.json"
        path.write_text(json.dumps(dict(product=["product"], tests=["test.py"], test=["true"])))
        self.invoke("--shadow", "init", "--host", "test", "--base", "main", "--route", "light", "--config", path)
        self.verify(self.invoke("--shadow", "status"), "--shadow")
        self.compare_next(self.invoke("--shadow", "next"), "--shadow")

    def test_interactive(self):
        path = self.data / "config.json"
        path.write_text(json.dumps(dict(product=["product"], tests=["test.py"], test=["true"],
                                        main_checkout="interactive")))
        self.invoke("init", "--host", "test", "--base", "main", "--route", "light", "--config", path)
        self.compare_next(self.invoke("next"))
        (self.main / "product").write_text("late")
        self.compare_next(self.invoke("next"))
        self.rust("snapshot", "--inspect", error="main_confirmation_required")

    def test_budget_not_ignored(self):
        self.start()
        path = self.data / "state.json"
        s = json.loads(path.read_text())
        del s["checksum"]
        s["config"]["task_budget"] = {"tokens": 1}
        path.write_text(json.dumps(dict(s, checksum=contract.canonical_hash(s))))
        if FULL_NEXT:
            expected = self.invoke("next")
            actual = self.rust("next", "--plugin-root", ROOT)
            self.assertTrue(actual["task_budget"]["paused"])
            elapsed = expected["task_budget"]["used"]["seconds"]
            self.assertIn(actual["task_budget"]["used"]["seconds"] - elapsed, (0, 1))
            actual["task_budget"]["used"]["seconds"] = elapsed
            self.assertEqual(actual, expected)
        else:
            self.rust("next", error="unsupported_task_budget")


if __name__ == "__main__":
    static = json.loads(Path(__file__).with_name("src").joinpath("steps.json").read_text())
    if static != json.loads(json.dumps(instructions.STEPS)):
        raise ValueError("instruction drift")
    result = unittest.main(argv=[sys.argv[0]], verbosity=2, exit=False)
    print(json.dumps(counts, sort_keys=True))
    sys.exit(not result.result.wasSuccessful())
