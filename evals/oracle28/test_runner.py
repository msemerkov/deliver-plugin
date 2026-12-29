"""Offline checks for the pinned 2.8 replay."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import run


class Isolation(unittest.TestCase):
    def test_inventory_and_residual(self):
        suites = {}
        for row in (run.MAPS / "baseline.tsv").read_text().splitlines()[1:]:
            name, cls, method = row.split("\t")
            suites.setdefault(name, []).append(f"{cls}.{method}")
        missing = run.residual(suites)
        self.assertEqual(len(suites), 25)
        self.assertEqual(sum(map(len, missing.values())), 42)
        self.assertEqual(len(missing["test_junit_script.py"]), 3)
        self.assertIn("Events.test_cross_runtime_retry", missing["event_contract.py"])
        self.assertNotIn("Evidence.test_resume_and_read_only", missing["read_contract.py"])
        self.assertEqual(len(missing["hook_contract.py"]), 2)
        del suites["chat_contract.py"]
        with self.assertRaises(ValueError):
            run.residual(suites)

    def test_no_inherited_host_settings(self):
        def preflight(*args, env, cwd, check):
            self.assertTrue(check)
            self.assertEqual(env["HOME"], str(Path(cwd) / "home"))
            self.assertEqual(env["GIT_ALLOW_PROTOCOL"], "file")
            self.assertEqual(env["PYTHONNOUSERSITE"], "1")
            self.assertNotIn("PYTHONPATH", env)
            self.assertNotIn("CODEX_HOME", env)
            self.assertNotIn("GH_TOKEN", env)
            self.assertTrue(all(Path(item).is_absolute() for item in os.get_exec_path(env)))
            self.assertIn("Draft202012Validator", args[0][-1])
            raise ImportError("missing validator")

        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, PATH=".:prefix::/usr/bin", PYTHONPATH="/wrong", CODEX_HOME="/home",
            GH_TOKEN="test-only",
        ), patch.object(run, "archive"), patch.object(run.subprocess, "run", preflight):
            for mode in ("full", "reference", "residual", "inventory", "package"):
                base = Path(tmp) / mode
                base.mkdir()
                with self.assertRaisesRegex(ImportError, "missing validator"):
                    run.run(base, mode)

    def test_prepared_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            run.archive(dest, run.BASE)
            snapshot = (dest / "bin/deliver-engine").read_bytes()
            self.assertIn("2.8.0", (dest / ".claude-plugin/plugin.json").read_text())
            work = run.prepare(dest)
            self.assertEqual((dest / "bin/deliver-engine").read_bytes(), snapshot)
            self.assertFalse((work / "Cargo.toml").exists())
            self.assertFalse((dest / ".git").exists())
            self.assertTrue((work / "hook_contract.py").is_file())
            self.assertTrue((work / "src/guidance.json").is_file())
            checks = (work / "checks_contract.py").read_text()
            compile(checks, "checks_contract.py", "exec")
            self.assertIn('diagnostic["detail"] = detail', checks)
            self.assertIn('self.assertEqual(expected,actual)', checks)
            doctor = (work / "read_contract.py").read_text()
            compile(doctor, "read_contract.py", "exec")
            self.assertIn('ORACLE_RUNTIME="native" if binary == RUST else "reference"', doctor)
            self.assertIn("auth status --hostname ' + host + '.com", doctor)
            client = (work / "client_contract.py").read_text()
            compile(client, "client_contract.py", "exec")
            self.assertEqual(client.count("oracle-secret-31"), 4)
            self.assertIn('self.assertNotIn(b"oracle-secret-31", p.stdout)', client)
            self.assertIn("auth status --hostname github.com", client)
            for table in ["steps.json", "guidance.json"]:
                self.assertEqual((work / "src" / table).read_bytes(),
                                 (run.ENGINE / "src" / table).read_bytes())
