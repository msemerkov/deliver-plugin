import json
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

from harness import Sandbox
from deliver_engine import decisions, diagnostics, store
from deliver_engine.workspace import ROOT


class Diagnostics(Sandbox):
    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)

    def test_base_policy_and_local_commands(self):
        Path(".github/workflows").mkdir(parents=True)
        Path(".github/deliver.json").write_text(json.dumps({
            "label_rules": {"docs": ["docs/**"]}, "required_checks": ["backend"]}))
        Path(".claude").mkdir()
        settings = Path(".claude/settings.json")
        settings.write_text(json.dumps({"permissions": {"ask": ["Edit(/**/scripts/**)"]}}))
        ci = Path(".github/workflows/ci.yml")
        ci.write_text("""jobs:
  test:
    steps:
      - if: "!contains(github.event.pull_request.labels.*.name, 'gate-change')"
        run: scripts/gate-files-check.sh
      - run: make test
      - run: |
          go test ./...
          touch dangerous
""")
        self.git("add", ".")
        self.git("commit", "-m", "repo rules")
        settings.write_text("{}")
        Path("scripts").mkdir()
        Path("scripts/tool x").touch()
        Path("docs").mkdir()
        Path("docs/help.md").touch()
        Path(".gitlab-ci.yml").write_text("job:\n  script:\n    - npm test\n")
        state = dict(diff_base=self.git("rev-parse", "HEAD"),
                     config={"test": ["make", "test"], "labels": [], "required_checks": ["lint"]})
        result = diagnostics.analyze(state)
        self.assertEqual(result["recommended_labels"], ["docs", "gate-change"])
        self.assertEqual(result["label_matches"]["gate-change"], ["scripts/tool x"])
        self.assertEqual(result["required_checks"], ["backend", "lint"])
        self.assertEqual(result["missing_local"], ["go test ./...", "npm test", "scripts/gate-files-check.sh"])
        self.assertEqual(state["config"]["labels"], [])
        self.assertFalse(Path("dangerous").exists())

    def test_base_requirements(self):
        self.assertEqual(diagnostics.base_requirements("HEAD"), [])
        Path(".github").mkdir()
        policy = Path(".github/deliver.json")
        policy.write_text(json.dumps({"required_checks": ["backend", "test"]}))
        self.git("add", ".")
        self.git("commit", "-m", "required checks")
        policy.write_text("{}")
        with patch.object(diagnostics, "_check_commands", side_effect=AssertionError):
            self.assertEqual(diagnostics.base_requirements("HEAD"), ["backend", "test"])
        for bad in ("{}", "{", '["lint","lint"]', '[null]', '["lint "]'):
            policy.write_text('{"required_checks":' + bad + '}')
            self.git("commit", "-am", "bad policy")
            with self.assertRaisesRegex(ValueError, "invalid_base_deliver_policy"):
                diagnostics.base_requirements("HEAD")

    def test_malformed_rules(self):
        Path(".github").mkdir()
        Path(".github/deliver.json").write_text("{")
        self.git("add", ".")
        self.git("commit", "-m", "broken rules")
        result = diagnostics.analyze(dict(diff_base=self.git("rev-parse", "HEAD"), config={}))
        self.assertIn("incomplete_base_policy_or_ci", result["warnings"])

    def test_doctor_redacts_credentials(self):
        self.git("remote", "set-url", "origin", "https://private-token@github.com/org/project")
        with patch.object(diagnostics, "_auth", return_value=False), \
             patch.object(decisions, "registered", return_value=False):
            report = diagnostics.doctor()
        self.assertFalse(report["ok"])
        self.assertFalse(report["checks"]["authenticated"])
        self.assertEqual(report["forge_cli"], "gh")
        self.assertNotIn("private-token", json.dumps(report))

    def test_doctor_uses_claude_checks_in_plugin_environment(self):
        os.environ["CLAUDE_PLUGIN_ROOT"] = str(ROOT)
        report = diagnostics.doctor()
        self.assertIn("claude_hooks_manifest", report["checks"])
        self.assertNotIn("codex_skill", report)
        self.assertNotIn("codex_install", report["checks"])

    def test_worktrees_and_bad_state(self):
        data = store.STATE.parent
        data.mkdir(parents=True)
        (data / "plan.md").write_text("plan")
        config = data / "config.json"
        config.write_text(json.dumps(dict(product=["product"], tests=["test.py"], test=["true"])))
        subprocess.check_output([ROOT / "bin/deliver-engine", "init", "--route", "light", "--base", "main",
                                 "--host", "test", "--config", config, "--data-class", "fixture"])
        other = self.root / "other tree"
        self.git("worktree", "add", "-b", "broken", str(other))
        (other / data).mkdir(parents=True)
        (other / store.STATE).write_text("invalid")
        result = diagnostics.status_all()
        self.assertEqual([x["branch"] for x in result["flows"]], ["feature/demo"])
        self.assertEqual([x["worktree"] for x in result["errors"]], [str(other)])
        os.chdir(self.main)
        self.assertEqual(diagnostics.status_all(), result)
        self.assert_main_intact()
