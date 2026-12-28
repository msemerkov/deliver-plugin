"""Cross-language checks for intake and private context artifacts."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
# Relocatable Git computes libexec relative to argv[0]. A temporary symlink
# would hide git-upload-pack from clone during a RED replay.
GIT_UPLOAD_PACK = Path(subprocess.check_output(["git", "--exec-path"], text=True).strip()) / "git-upload-pack"
RUST = HERE / "target/debug/deliver-engine"
PY = ROOT / "bin/deliver-engine"
sys.path.insert(0, str(ROOT / "tests/engine"))
os.environ.pop("DELIVER_TEST_CLI", None)
import test_route_advice
import test_context
from harness import Sandbox
import test_routes_cli
import test_budget
from deliver_engine import store


def run(binary, cwd, args):
    with tempfile.TemporaryDirectory() as tools:
        (Path(tools) / "git").symlink_to(shutil.which("git"))
        if GIT_UPLOAD_PACK.is_file():
            (Path(tools) / "git-upload-pack").symlink_to(GIT_UPLOAD_PACK)
        return subprocess.run([binary, *args], cwd=cwd, capture_output=True, text=True,
                              timeout=20, stdin=subprocess.DEVNULL,
                              env=dict(os.environ, PATH=tools) if binary == RUST else os.environ)


def answer(test, binary, cwd, args):
    p = run(binary, cwd, args)
    test.assertIn(p.returncode, (0, 1), p)
    test.assertEqual(p.stdout if p.returncode else p.stderr, "")
    return p.returncode, json.loads(p.stderr if p.returncode else p.stdout)


class Advice(test_route_advice.Advice):
    def run_cli(self, *args):
        p = super().run_cli(*args)
        r = run(RUST, self.root, ("recommend-route", *args))
        self.assertEqual(p.returncode, r.returncode, args)
        for a, b in ((p.stdout, r.stdout), (p.stderr, r.stderr)):
            self.assertEqual(json.loads(a) if a else a, json.loads(b) if b else b)
        return p

    def test_patterns_and_validation(self):
        for profile in ['sensitive_paths: ["src/[ab]*/?.rs"]',
                        'sensitive_paths:\n- src/*\nlocal_checks:\n  - id: lint\n    argv:\n      - truex\n    required: false',
                        'required_checks: ["check\u200bname"]', 'required_checks: ["two words"]',
                        'test: []', 'required_checks: [unit, unit]', 'forge: other',
                        'local_checks: [{"id":"lint","id":"lint","argv":["x"],"required":true}]']:
            with self.subTest(profile=profile):
                self.profile.write_text(profile)
                self.advise(["src/abc/x.rs", "src/c/z.rs"], 1)


class Compare:
    maxDiff = None

    def pair(self, *args):
        expected = answer(self, PY, self.wt, args)
        path = self.wt / ".agents/deliver/handoffs"
        def saved():
            return {p.name: (p.readlink() if p.is_symlink() else p.read_bytes()) for p in path.glob("*.json")}
        oracle = saved()
        # A previous Python write must not mask a missing Rust artifact.
        if expected[0] == 0 and "handoff" in args:
            Path(expected[1]["pointer"]["handoff_path"]).unlink()
        actual = answer(self, RUST, self.wt, args)
        self.assertEqual(actual, expected, args)
        self.assertEqual(saved(), oracle)
        for p in path.glob("*.json"):
            if not p.is_symlink():
                self.assertEqual(p.stat().st_mode & 0o777, 0o600)
        return actual[1]


class Context(Compare, test_context.Context):
    def test_four(self):
        for args in [("analyze",), ("recommend-route", "--route", "light", "--class", "patch"),
                     ("handoff",), ("read", "--refresh", "--consumer", "one", "product")]:
            with self.subTest(args=args):
                self.pair(*args)

    def test_handoff(self):
        original = store.STATE.read_bytes()
        for role in ["orchestrator", "deliver-implementer", "tester", "bad/role"]:
            self.pair("handoff", "--role", role, "--used", "10", "--budget", "20")
        self.pair("--compact", "handoff")
        self.pair("handoff", "--budget", "0")
        Path("product").write_text("pending")
        self.pair("handoff", "--role", "implementer")
        self.assertEqual(original, store.STATE.read_bytes())

    def test_read(self):
        Path("файл").write_text("привет 😀\n\t")
        args = ("read", "--consumer", "test", "файл", "product", "файл", "--used", "3")
        first = answer(self, RUST, self.wt, args)[1]
        self.assertEqual(first["files"][0]["text"], "привет 😀\n\t")
        self.assertEqual(len(first["files"]), 2)
        self.assertTrue(answer(self, PY, self.wt, args)[1]["files"][0]["unchanged"])
        self.pair(*args)
        self.pair(*args, "--refresh", "--budget", "1")
        self.pair("--compact", "read", "--consumer", "second", "--refresh", ".agents/deliver/plan.md")
        self.pair("read", "--consumer", "test", "--used", "-1", "product")
        self.pair("--shadow", "read", "--consumer", "test", "product")

    def test_private(self):
        Path("link").symlink_to("product")
        Path("binary").write_bytes(b"x\0y")
        Path("large").write_bytes(b"a" * (512*1024+1))
        Path(".env.local").write_text("private")
        Path("copy").hardlink_to("product")
        for path in ["link", "binary", "large", "copy", ".env.local", ".git",
                     ".agents/deliver/state.json", "../outside", "/absolute", "missing"]:
            with self.subTest(path=path):
                self.assertFalse(self.pair("read", "--consumer", "test", path)["accepted"])
        self.assertFalse(list(Path(".agents/deliver/handoffs").glob("*.json")))


    def test_prior_report(self):
        for i, (kind, step) in enumerate([("implement", "review"), ("review", "implement"),
                                          ("implement", "review")]):
            self.s["step"] = step
            store.append(self.s, str(i), "request", kind, kind, "engine")
        self.s["cycles"]["code_review"] = 1
        store.persist(self.s)
        args = ("handoff", "--role", "correctness-reviewer")
        self.assertIn("missing_prior_report_path", self.pair(*args)["warnings"])
        reports = Path(".agents/deliver/reports")
        reports.mkdir()
        (reports / "demo-1-deliver-correctness-reviewer.json").write_text("{}")
        (reports.parent / "diff-snapshot-1.patch").touch()
        self.assertIn("prior_snapshot_path", self.pair(*args))

    def test_literal_and_isolation(self):
        Path("--compact").write_text("literal")
        self.pair("read", "--refresh", "--consumer", "test", "--", "--compact")
        args = ("read", "--consumer", "test", "product")
        for key in ["session_id", "flow_id"]:
            answer(self, PY, self.wt, args)
            self.s[key] = "changed"
            store.persist(self.s)
            self.assertIn("text", answer(self, RUST, self.wt, args)[1]["files"][0])
            self.pair(*args)

    def test_exclusive_lock(self):
        with store.lock():
            child = subprocess.Popen([RUST, "handoff"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                with self.assertRaises(subprocess.TimeoutExpired):
                    child.communicate(timeout=0.25)
                self.assertFalse(Path(".agents/deliver/handoffs").exists())
            except BaseException:
                child.kill()
                child.communicate()
                raise
        out, err = child.communicate(timeout=10)
        self.assertEqual((child.returncode, err), (0, b""))
        self.assertEqual(json.loads(out), self.pair("handoff"))

    def test_analysis(self):
        Path(".github/workflows").mkdir(parents=True)
        policy = Path(".github/deliver.json")
        policy.write_text(json.dumps(dict(label_rules={"docs": ["docs/**"]}, required_checks=["lint"])))
        workflow = Path(".github/workflows/ci.yml")
        workflow.write_text("jobs:\n  test:\n    steps:\n      - run: make test\n      - run: touch dangerous\n")
        self.git("add", ".github")
        self.git("commit", "-m", "base policy")
        self.s["diff_base"] = self.git("rev-parse", "HEAD")
        store.persist(self.s)
        policy.write_text("{}")
        Path("docs").mkdir()
        Path("docs/help.md").touch()
        result = self.pair("analyze", "--compact")
        self.assertIn("docs", result["recommended_labels"])
        self.assertIn("lint", result["required_checks"])
        store.persist(dict(self.s, mode="shadow"))
        self.pair("--shadow", "analyze")
        self.assertFalse(Path("dangerous").exists())

    def test_failed_batch_and_cache(self):
        args = ("read", "--consumer=x", "product")
        Path("bad").write_bytes(b"\xff")
        self.pair(*args, "bad")
        self.assertFalse(answer(self, RUST, self.wt, args)[1]["files"][0]["unchanged"])
        path = next(Path(".agents/deliver/handoffs").glob("reads-*"))
        path.write_text("[]")
        self.assertIn("text", answer(self, RUST, self.wt, args)[1]["files"][0])
        path.unlink()
        path.symlink_to(Path("product").absolute())
        self.pair(*args)
        self.assertEqual(Path("product").read_text(), "initial")

    def test_binding_and_scope(self):
        self.s["config"]["tests"] = ["product"]
        store.persist(self.s)
        self.pair("handoff", "--role=implementer")
        self.s["flow_id"] = "a" * 129
        store.persist(self.s)
        self.pair("handoff")
        self.pair("read", "--consumer", "x", "product")


class Routes(Compare, test_routes_cli.MajorRoutes):
    def invoke(self, *args, error=None):
        result = super().invoke(*args, error=error)
        if "handoff" in args:
            self.pair(*args)
        elif not error and args[0] in ("event", "init"):
            self.pair("handoff")
            role = {"implement": "implementer", "tests": "tester", "red": "tester"}.get(result["step"])
            if role:
                self.pair("handoff", "--role", role)
        return result


class Budget(Compare, Sandbox):
    def setUp(self):
        super().setUp()
        self.data = self.wt / ".agents/deliver"
        self.data.mkdir(parents=True)
        (self.data / "plan.md").write_text("confirmed")
        self.config = self.data / "config.json"
        os.environ["CODEX_THREAD_ID"] = "root"
    init = test_budget.Budget.init
    cmd = test_budget.Budget.cmd
    usage = test_budget.Budget.usage

    def checkpoint(self, limit, *args):
        flow = self.init(tokens=limit)
        path = self.data / "state.json"
        original = path.read_bytes()
        manifest = self.usage(flow)
        result = answer(self, RUST, self.wt, args)
        checkpoint = path.read_bytes()
        self.assertEqual(json.loads(checkpoint)["budget_sample"]["tokens"], 30)
        self.cmd("status")
        path.write_bytes(original)
        self.assertEqual(answer(self, PY, self.wt, args), result)
        self.assertEqual(path.read_bytes(), checkpoint)
        manifest.unlink()
        self.pair("handoff")
        self.assertEqual(path.read_bytes(), checkpoint)

    def test_missing_arguments_do_not_checkpoint_usage(self):
        flow = self.init(tokens=100)
        self.usage(flow)
        path = self.data / "state.json"
        original = path.read_bytes()
        for args in [("read",), ("read", "product"), ("read", "--consumer", "x")]:
            p, r = (run(binary, self.wt, args) for binary in (PY, RUST))
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual((r.returncode, r.stdout), (p.returncode, p.stdout))
            self.assertEqual(r.stderr.splitlines()[-1], p.stderr.splitlines()[-1])

    def test_pause(self):
        self.checkpoint(25, "read", "--consumer", "x", "product")

    def test_active(self):
        self.checkpoint(100, "handoff")


if __name__ == "__main__":
    unittest.main()
