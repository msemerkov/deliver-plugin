"""Differential replay in disposable linked worktrees, including real terminal I/O."""
import hashlib
import json
import os
from pathlib import Path
import pty
import sys
import signal
import time
import subprocess
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_fixture import NATIVE, check_version, project
from context_contract import PY, RUST, Sandbox, answer
from deliver_engine import store
from test_profile import PROFILE
import test_budget


class Intake(Sandbox):
    maxDiff = None

    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        self.data = Path(".agents/deliver")
        self.data.mkdir(parents=True)
        (self.data / "plan.md").write_text("approved")
        self.config = self.data / "config.json"
        self.cfg = dict(product=["product"], tests=["test.py"], test=["true"])
        self.args = ("--config", str(self.config), "--base", "main", "--route", "light")
        self.save()
        self.metrics = self.main / ".git/deliver-metrics"

    def save(self, **kw):
        self.config.write_text(json.dumps({**self.cfg, **kw}))

    def pair(self, *args):
        p = answer(self, PY, self.wt, args)
        self.assertEqual(p, answer(self, RUST, self.wt, args), args)
        return p

    def start(self, *args):
        shadow = "--shadow" in args
        path = store.SHADOW if shadow else store.STATE
        progress = self.data / "progress.json"
        cache = self.data / "fingerprints.bin"
        def capture(cli):
            code, result = answer(self, cli, self.wt, args)
            self.assertEqual(code, 0, result)
            state = store.load(path)
            flow = state.pop("flow_id")
            self.assertEqual(result.pop("flow_id"), flow)
            self.assertRegex(flow, "^[0-9a-f]{32}$")
            at = state["journal"][0].pop("at")
            metric = self.metrics / (hashlib.sha256(flow.encode()).hexdigest() + ".json")
            row = json.loads(metric.read_bytes())
            check_version(self, cli == RUST, state, result, row)
            for key in ["started", "updated"]:
                self.assertEqual(row.pop(key), at.replace("Z", "+00:00"))
            for f in [path, metric] + ([] if shadow else [progress]):
                self.assertEqual(f.stat().st_mode & 0o777, 0o600)
            if shadow:
                self.assertFalse(progress.exists() or cache.exists() or (self.data / "reports").exists())
            return result, state, row, None if shadow else (progress.read_bytes(), cache.read_bytes())
        expected = capture(PY)
        path.unlink()
        for f in [progress, cache]:
            f.unlink(missing_ok=True)
        if not shadow:
            (self.data / "reports").rmdir()
        actual = capture(RUST)
        self.assertEqual(expected, actual)
        self.pair(*(["--shadow"] if shadow else []), "next")
        self.assertEqual(self.pair(*args)[0], 1)
        self.assert_main_intact()
        return actual[1]

    def test_light(self):
        os.environ["CODEX_THREAD_ID"] = "demo"
        self.pair("profile", *self.args)
        self.start("init", *self.args, "--host", "codex", "--compact")
        # Python must be able to advance Rust's revision, then Rust must read it.
        old = store.load(store.STATE)
        Path("product").write_text("first change")
        code, result = answer(self, PY, self.wt, ("event", "implement", "--flow", old["flow_id"],
                                                "--id", "implementation", "--rev", "0"))
        self.assertEqual(code, 0, result)
        self.assertEqual(self.pair("next")[1]["step"], "tests")

    def test_spec(self):
        self.save(expected_failure="failure", **(project() if NATIVE else dict(test=["python3", "-B", "test.py"])))
        self.start("init", *self.args, "--route=spec", "--class", "minor", "--order", "tests-first")

    def test_contract(self):
        self.save(contracts=["api.txt"], auto_publish=True, auto_labels=True, message="test")
        self.start("init", *self.args, "--route", "contract-first", "--class", "major", "--forge", "gitlab")

    def test_prototype(self):
        self.start("init", *self.args, "--route", "prototype-first", "--class", "major")

    def test_shadow(self):
        self.start("--shadow", "init", *self.args)

    def test_budget(self):
        os.environ["CODEX_THREAD_ID"] = "demo"
        self.save(task_budget={"tokens": 300, "cost_usd": 0.1})
        self.start("init", *self.args, "--host", "codex")

    def test_invalid(self):
        for change in [dict(timeout=False), dict(tests=["product"]), dict(product=["../x"]),
                       dict(product=[".agents/deliver"]), dict(test=[]), dict(task_budget={"seconds":0}),
                       dict(required_checks=["a","a"]), dict(labels=["-x"]), dict(unknown=True),
                       dict(local_checks=[dict(id="test", argv=["a"], required=True)]),
                       dict(regression={"id":"x", "format":"pytest", "path":"test.py"})]:
            with self.subTest(change=change):
                self.save(**change)
                self.assertEqual(self.pair("profile", *self.args)[0], 1)
        self.config.write_text('{"a":1,"a":2}')
        self.pair("profile", *self.args)
        self.assertFalse((self.data / "engine.lock").exists())

    def test_dirty_and_missing(self):
        (self.data / "plan.md").unlink()
        self.pair("init", *self.args)
        (self.data / "plan.md").touch()
        Path("product").write_text("dirty")
        self.pair("init", *self.args)
        self.assertFalse(store.STATE.exists())

    def test_profile(self):
        Path(".deliver.yaml").write_text(PROFILE)
        Path(".github").mkdir()
        Path(".github/deliver.json").write_text('{"required_checks":["shared","policy"]}')
        self.git("add", ".github", ".deliver.yaml")
        self.git("commit", "-m", "profile")
        self.save(required_checks=["shared","extra"])
        args = ("--config",str(self.config),"--diff-base","HEAD")
        plan = self.pair("profile", *args)[1]
        self.assertEqual(plan["sources"]["required_checks"]["shared"], ["profile","task","base"])
        self.pair("init", *args)
        self.pair("profile", *args, "--approve")
        self.pair("--shadow", "profile", *args, "--approve")
        for reply in ["no", "approve " + plan["commands_digest"][:12]]:
            master, slave = pty.openpty()
            try:
                with subprocess.Popen([RUST, "profile", "--approve", *args], stdin=slave, stderr=slave,
                                      stdout=subprocess.PIPE) as proc:
                    os.write(master, (reply+"\n").encode())
                    output = proc.communicate(timeout=10)[0]
                    self.assertEqual(proc.returncode, int(reply=="no"))
                    prompt = os.read(master, 16384).decode().splitlines()
                    self.assertIn("approve " + plan["commands_digest"][:12], prompt)
                    self.assertEqual(json.loads(next(line for line in prompt if line.startswith("{"))), plan)
                    if output:
                        self.assertEqual(json.loads(output)["approval"], "approved")
            finally:
                os.close(master)
                os.close(slave)
            self.assertEqual(self.pair("profile", *args)[1]["approval"], "required" if reply=="no" else "approved")
        # A receipt is shared by worktrees of one repository only.
        sibling = self.root / "sibling"
        self.git("worktree", "add", "-b", "sibling", str(sibling), "HEAD")
        outside = self.root / "other"
        self.git("init", "-b", "main", str(outside), cwd=self.root)
        (outside / ".deliver.yaml").write_text(PROFILE)
        self.git("add", ".deliver.yaml", cwd=outside)
        self.git("commit", "-m", "profile", cwd=outside)
        for cwd, expected in [(sibling, "approved"), (outside, "required")]:
            for cli in (PY, RUST):
                result = answer(self, cli, cwd, ("profile", "--config", str(self.config.resolve())))
                self.assertEqual(result[1]["approval"], expected)
        self.save(test=["different"])
        self.assertEqual(self.pair("profile", *args)[1]["approval"], "required")
        self.save(required_checks=["shared","extra"])
        self.start("init", *args)


    def test_bad_profile(self):
        for profile in ["route: light\nroute: spec", "base: !!python/object:bad", "auto_publish: true",
                        "local_checks: [1]", "sensitive_paths: [\"../outside\"]", '{"required_checks": [1]}',
                        "test: echo", "base: " + "x" * 65536]:
            with self.subTest(profile=profile[:30]):
                Path(".deliver.yaml").write_text(profile)
                self.assertEqual(self.pair("profile", *self.args)[0], 1)

    def test_policy_failure(self):
        Path(".github").mkdir()
        Path(".github/deliver.json").write_text('{"required_checks":["a","a"]}')
        self.git("add", ".github")
        self.git("commit", "-m", "bad policy")
        self.pair("init", *self.args, "--diff-base", "HEAD")
        self.assertFalse(store.STATE.exists())

    def test_concurrent_init(self):
        args = ("init", *self.args)
        with subprocess.Popen([RUST, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE) as first:
            other = answer(self, PY, self.wt, args)
            out, err = first.communicate(timeout=15)
        self.assertEqual(other[0] + first.returncode, 1)
        result = json.loads(out or err)
        self.assertEqual((other[1] if other[0] else result)["reason"], "state_exists_or_wrong_mode")
        self.assertEqual((result if other[0] else other[1])["flow_id"], store.load(store.STATE)["flow_id"])
        self.assertEqual(len(list(self.metrics.glob("*.json"))), 1)


def edit_before_commit(self, args, reason, edit, target=store.STATE):
    """Stop the writer after fsync, simulate an unlocked edit, then expect rejection."""
    env = dict(os.environ, DELIVER_TEST_REQUEST=json.dumps(args),
               DELIVER_TEST_PAUSE=f"{target}:synced", DELIVER_TEST_REJECTION=reason)
    with subprocess.Popen([self.binary, "--ignored", "--exact", "storage::crash_writer"],
                          env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                pid, status = os.waitpid(child.pid, os.WUNTRACED | os.WNOHANG)
                if pid:
                    self.assertTrue(os.WIFSTOPPED(status))
                    break
                time.sleep(0.01)
            else:
                self.fail("writer did not stop")
            edit()
            child.send_signal(signal.SIGCONT)
            output = child.communicate(timeout=10)
            self.assertEqual(child.returncode, 0, output)
        finally:
            if child.poll() is None:
                child.kill()


def crash_binary():
    if "RUST_TEST_EXE" in os.environ:
        return Path(os.environ["RUST_TEST_EXE"]).resolve()
    records = subprocess.check_output(["cargo","test","--features","legacy-compat","--bin","deliver-engine","--no-run","--locked","--offline","--message-format=json"],
                                      cwd=Path(__file__).parent, text=True)
    return next(Path(rec["executable"]) for rec in map(json.loads, records.splitlines())
                if rec.get("executable") and rec["profile"]["test"])


class Recovery(Sandbox):
    @classmethod
    def setUpClass(cls):
        cls.binary = crash_binary()

    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        self.data = Path(".agents/deliver")
        self.data.mkdir(parents=True)
        (self.data / "plan.md").write_text("approved")
        config = self.data / "config.json"
        config.write_text(json.dumps(dict(product=["product"], tests=["test.py"], test=["true"])))
        self.args = ("init", "--config", str(config), "--base", "main", "--route", "light")
        self.metrics = self.main / ".git/deliver-metrics"

    def kill(self, file, point, args):
        env = dict(os.environ, DELIVER_TEST_REQUEST=json.dumps(args), DELIVER_TEST_CRASH=f"{file}:{point}")
        proc = subprocess.run([self.binary, "--ignored", "--exact", "storage::crash_writer"],
                              env=env, capture_output=True, timeout=15)
        self.assertEqual(proc.returncode, -signal.SIGKILL, (proc.stdout, proc.stderr))

    def test_late_state_is_never_replaced(self):
        for path, args in [(store.STATE, self.args), (store.SHADOW, ("--shadow", *self.args))]:
            original = b'{"version":1,"current_step":3}'
            edit_before_commit(self, args, "state_exists_or_wrong_mode",
                               lambda: path.write_bytes(original), target=path)
            self.assertEqual(path.read_bytes(), original)
            self.assertFalse(self.metrics.exists())
            self.assertFalse((self.data / "progress.json").exists())

    def test_linked_state_repair(self):
        self.check_repair(store.STATE, "linked")

    def test_before_rename(self):
        for phase in ["partial", "synced"]:
            self.kill(store.STATE, phase, self.args)
            self.assertFalse(store.STATE.exists())
            self.assertFalse(self.metrics.exists())
        self.assertEqual(answer(self, RUST, self.wt, self.args)[0], 0)
        self.assertEqual(store.load(store.STATE)["revision"], 0)
        self.assertEqual(len(list(self.metrics.glob("*.json"))), 1)

    def check_repair(self, file, point, shadow=False):
        args = ("--shadow", *self.args) if shadow else self.args
        self.kill(file, point, args)
        path = store.SHADOW if shadow else store.STATE
        state = store.load(path)
        original = path.read_bytes()
        progress = self.data / "progress.json"
        self.assertEqual(answer(self, RUST, self.wt, (*args, "--host", "test"))[0], 1)
        self.assertFalse(self.metrics.exists())
        self.assertEqual(answer(self, RUST, self.wt, args)[1]["reason"], "state_exists_or_wrong_mode")
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(progress.exists(), not shadow)
        if not shadow:
            self.assertEqual(json.loads(progress.read_bytes()), store.progress(state))
        self.assertFalse(path.with_suffix(".init-pending").exists())
        self.assertEqual(len(list(self.metrics.glob("*.json"))), 1)
        next_args = ("--shadow","next") if shadow else ("next",)
        self.assertEqual(answer(self, PY, self.wt, next_args)[1]["flow_id"], state["flow_id"])

    def test_after_rename(self):
        self.check_repair(store.STATE, "renamed")

    def test_after_directory_sync(self):
        self.check_repair(store.STATE, "committed")

    def test_between_projections(self):
        self.check_repair(self.data / "progress.json", "committed")

    def test_shadow(self):
        self.check_repair(store.SHADOW, "committed", True)

    def test_existing_document(self):
        answer(self, PY, self.wt, self.args)
        args = ("handoff",)
        original = answer(self, PY, self.wt, args)[1]
        path = Path(original["pointer"]["handoff_path"]).relative_to(self.wt)
        for phase in ["partial", "synced", "renamed", "committed"]:
            self.kill(path, phase, (*args, "--budget", "1"))
            value = json.loads(path.read_bytes())
            if phase in ("partial", "synced"):
                self.assertEqual(value, original)
            else:
                self.assertEqual(value["context_budget"]["limit"], 1)
                self.assertEqual(value["pointer"], original["pointer"])
        self.assertEqual(answer(self, PY, self.wt, args)[1], original)

    def test_budget_checkpoint(self):
        os.environ["CODEX_THREAD_ID"] = "root"
        config = self.data / "config.json"
        config.write_text(json.dumps(dict(json.loads(config.read_bytes()), task_budget={"tokens": 25})))
        flow = answer(self, PY, self.wt, (*self.args, "--host", "codex"))[1]
        test_budget.Budget.usage(self, flow)
        original = store.STATE.read_bytes()
        for phase in ["partial", "synced", "renamed", "committed"]:
            self.kill(store.STATE, phase, ("handoff",))
            current = store.load(store.STATE)
            if phase in ("partial", "synced"):
                self.assertEqual(store.STATE.read_bytes(), original)
            else:
                self.assertEqual(current["budget_sample"]["tokens"], 30)
                self.assertEqual(current["revision"], 0)
                store.STATE.write_bytes(original)
        self.assertEqual(answer(self, RUST, self.wt, ("handoff",))[0], 1)
        self.assertEqual(store.load(store.STATE)["budget_sample"]["tokens"], 30)

    def test_changed_revision(self):
        self.kill(store.STATE, "committed", self.args)
        state = store.load(store.STATE)
        state["step"] = "tests"
        store.append(state, "next", "test", "implement", "implement", "engine")
        store.persist(state)
        original = store.STATE.read_bytes()
        self.assertEqual(answer(self, RUST, self.wt, self.args)[0], 1)
        self.assertFalse(self.metrics.exists())
        self.assertEqual(store.STATE.read_bytes(), original)

    def test_damaged_state(self):
        self.kill(store.STATE, "committed", self.args)
        data = json.loads(store.STATE.read_bytes())
        data["session_id"] = "changed"
        store.STATE.write_text(json.dumps(data))
        self.assertEqual(answer(self, RUST, self.wt, self.args)[0], 1)
        self.assertFalse(self.metrics.exists())
        self.assertEqual(json.loads(store.STATE.read_bytes()), data)


if __name__ == "__main__":
    unittest.main()
