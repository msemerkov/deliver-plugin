"""Deterministic process and parsing budgets, plus parity with Git plumbing."""
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from harness import Sandbox
from deliver_engine import cli, intake, store, workflow, workspace as ws


class CliCost(Sandbox):
    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        ws.DATA.mkdir(parents=True)
        (ws.DATA / "plan.md").write_text("confirmed")
        config = ws.DATA / "config.json"
        config.write_text(json.dumps(dict(product=["product"], tests=["test.py"], test=["true"])))
        workflow.initialize(intake.Start(config=str(config), route="light", base="main"))

    def test_one_state_read_and_fresh_identity(self):
        with patch.object(json, "loads", wraps=json.loads) as parse, \
             patch.object(ws, "git", wraps=ws.git) as git:
            self.assertEqual(intake.engine_mode(), {"mode": "enforce"})
            self.assertEqual(parse.call_count, 1)
            self.assertLessEqual(git.call_count, 2)
        self.git("branch", "-m", "feature/moved")
        with self.assertRaisesRegex(ValueError, "wrong_worktree_or_branch"):
            store.load(store.STATE)

    def test_checkout_matches_independent_commands(self):
        def compare():
            with patch.object(ws, "git", wraps=ws.git) as git:
                actual = ws.checkout(".")
                self.assertLessEqual(git.call_count, 2)
            self.assertEqual(actual, dict(head=self.git("rev-parse", "HEAD"),
                                         branch=self.git("branch", "--show-current"),
                                         index=ws.digest(ws.git("ls-files", "-s", "-z")),
                                         files=ws.tree()))
        Path("100644 " + "a"*40 + " 0\tname\n? path").write_text("new")
        self.git("update-index", "--skip-worktree", "product")
        compare()
        self.git("update-index", "--no-skip-worktree", "product")
        self.git("checkout", "--detach", "-q")
        compare()
        with self.assertRaisesRegex(ValueError, "git_symbolic-ref_failed"):
            store.load(store.STATE)

    def test_conflict_stages_and_rename(self):
        self.git("mv", "product", "new name")
        blob = self.git("rev-parse", "HEAD:product")
        data = "".join(f"100644 {blob} {stage}\tconflict\n" for stage in (1, 2, 3))
        subprocess.run(["git", "update-index", "--index-info"], input=data, text=True, check=True)
        Path("conflict").write_text("unresolved")
        actual = ws.checkout(".")
        self.assertEqual(actual["index"], ws.digest(ws.git("ls-files", "-s", "-z")))
        self.assertEqual(actual["files"], ws.tree())

    def test_selected_parser_matches_full_cli(self):
        full = cli.build_parser()
        examples = {"steps": ["light"], "set-default": ["legacy"],
                    "recommend-route": ["--route", "light", "--class", "patch"],
                    "event": ["implement"], "read": ["--consumer", "demo", "product"]}
        for name in cli.COMMANDS:
            with self.subTest(command=name):
                args = ["--shadow", name, "--compact", *examples.get(name, [])]
                if name in ("init", "migrate", "profile"):
                    args.extend(["--config", "config.json"])
                if name in ("review-main", "ship", "extend-budget", "event", "run"):
                    args.extend(["--flow", "f", "--rev", "3"])
                if name in ("event", "run"):
                    args.extend(["--id", "request"])
                if name == "extend-budget":
                    args.extend(["--limits", "{}"])
                self.assertEqual(full.parse_args(args), cli.build_parser(name).parse_args(args))

    def test_cold_next_imports(self):
        script = """import sys
from deliver_engine import cli
sys.argv = ['deliver-engine', 'next']
assert cli.main() == 0
from deliver_engine import store
store.STATE.write_text('{}')
assert cli.main() == 1
for mod in ('deliver_engine.arguments', 'deliver_engine.matrix', 'deliver_engine.transitions', 'deliver_engine.metrics', 'deliver_engine.publish',
            'deliver_engine.diagnostics', 'deliver_engine.route_advice', 'deliver_engine.actions', 'deliver_engine.workflow', 'deliver_engine.context', 'deliver_engine.intake', 'deliver_engine.recovery', 'xml.etree.ElementTree'):
    assert mod not in sys.modules, mod
"""
        subprocess.run([sys.executable, "-B", "-c", script], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                       env=dict(os.environ, PYTHONPATH=str(ws.ROOT/"lib")))

    def test_branch_and_tag_with_same_name(self):
        self.git("tag", "feature/demo")
        self.assertEqual(ws.identity()["branch"], self.git("symbolic-ref", "--short", "HEAD"))
        self.assertEqual(ws.checkout(".")["branch"], self.git("branch", "--show-current"))

    def test_mode_never_uses_a_previous_revision(self):
        self.assertEqual(intake.engine_mode(), {"mode": "enforce"})
        data = json.loads(store.STATE.read_text())
        data["revision"] += 1
        store.STATE.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "state_checksum_mismatch"):
            intake.engine_mode()

    def test_atomic_writer_preserves_sync_and_private_files(self):
        target = ws.DATA / "example.json"
        with patch.object(os, "fsync", wraps=os.fsync) as sync:
            store.atomic(target, {"z": 0, "a": 1})
        self.assertEqual(sync.call_count, 2)
        self.assertEqual(target.read_bytes(), b'{"a": 1, "z": 0}\n')
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        collision = ws.DATA / (".deliver-" + "00"*16)
        collision.symlink_to(target.name)
        with patch.object(os, "urandom", return_value=bytes(16)), self.assertRaises(FileExistsError):
            store.atomic(target, {})
        self.assertTrue(collision.is_symlink())
        collision.unlink()
        with patch.object(os, "fsync", side_effect=OSError), self.assertRaises(OSError):
            store.atomic(target, {})
        self.assertEqual(target.read_bytes(), b'{"a": 1, "z": 0}\n')
        self.assertFalse(list(ws.DATA.glob(".deliver-*")))

    def test_common_invocations_match_argparse(self):
        full = cli.build_parser()
        binding = ["--flow", "f"*32, "--rev", "42", "--id", "checks-42"]
        for prefix in ([], ["--compact"], ["--shadow"], ["--compact", "--shadow"]):
            for cmd in (["run", *binding], ["event", "implement", *binding],
                        ["event", "approve", *binding], ["event", "published", *binding, "--mr-id", "3"],
                        ["run", *binding, "--polls", "9"], ["run", *binding, "--compact"],
                        ["run", *binding, "--rev", "100"], ["next"], ["status"], ["status", "--all"],
                        ["preflight"], ["mode"], ["git-check"], ["resume"]):
                argv = prefix + cmd
                with self.subTest(argv=argv):
                    self.assertEqual(vars(cli.parse_args(argv)), vars(full.parse_args(argv)))

    def test_invalid_invocations_reach_argparse(self):
        import io
        for tail in (["--flow", "f", "--rev", "1", "--id", "--shadow"],
                     ["--flow", "--help", "--rev", "1", "--id", "id"],
                     ["--flow", "f", "--rev", "oops", "--id", "id"],
                     ["--flow", "f", "--rev", "1", "--id", "id", "--bogus"]):
            with self.subTest(tail=tail), patch.object(sys, "stderr", io.StringIO()):
                with self.assertRaises(SystemExit) as exc:
                    cli.parse_args(["run", *tail])
                self.assertEqual(exc.exception.code, 2)

    def test_forge_choices_match_installed_adapters(self):
        from deliver_engine import core, publish
        self.assertEqual(core.FORGES, tuple(publish.ADAPTERS))

    def test_migration_only_adds_legacy_step(self):
        start = intake.Start(config="cfg")
        migration = intake.Migration(config="cfg")
        self.assertEqual(migration._asdict(), dict(start._asdict(), from_step=None))
        self.assertEqual((start.command, migration.command), ("init", "migrate"))
