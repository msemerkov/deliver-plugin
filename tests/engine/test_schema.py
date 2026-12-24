"""Contract checks use actual CLI output and the persisted, checksummed envelope."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import unittest

from harness import Sandbox

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "lib"))
from deliver_engine import store
from deliver_engine.workspace import digest

STATE = json.loads((ROOT / "schemas/flow-state-v2.schema.json").read_text())
EVENT = json.loads((ROOT / "schemas/flow-event-v2.schema.json").read_text())
try:
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource
except ModuleNotFoundError as e:
    if e.name != "jsonschema":
        raise
    VALIDATOR = None
else:
    for schema in (STATE, EVENT):
        Draft202012Validator.check_schema(schema)
    registry = Registry().with_resource(EVENT["$id"], Resource.from_contents(EVENT))
    VALIDATOR = Draft202012Validator(STATE, registry=registry)


class SchemaExamples(Sandbox):
    def setUp(self):
        super().setUp()
        data = self.wt / ".agents/deliver"
        data.mkdir(parents=True)
        self.file = data / "shadow.json"
        config = data / "config.json"
        config.write_text(json.dumps(dict(product=["product"], tests=["test.py"], test=["true"])))
        (data / "plan.md").write_text("approved")
        self.cmd("init", "--route", "light", "--base", "main", "--config", config,
                 "--host", "test", "--data-class", "fixture", "--forge", "github")

    def cmd(self, *args):
        process = subprocess.run([ROOT / "bin/deliver-engine", "--shadow", *args],
                                 cwd=self.wt, text=True, capture_output=True)
        self.assertEqual(process.returncode, 0, (args, process.stderr))
        self.state = json.loads(self.file.read_text())
        self.assertEqual(json.loads(process.stdout)["step"], self.state["step"])
        self.assertFalse(set(STATE["required"]) - self.state.keys())
        for event in self.state["journal"]:
            self.assertFalse(set(EVENT["required"]) - event.keys())
        copy = self.state.copy()
        self.assertEqual(copy.pop("checksum"), digest(copy))
        store.validate(copy)
        if VALIDATOR:
            VALIDATOR.validate(self.state)

    def send(self, kind, **evidence):
        revision = str(self.state["revision"])
        self.cmd("event", kind, "--flow", self.state["flow_id"], "--rev", revision,
                 "--id", "case-" + revision, "--observed", json.dumps(evidence))

    def test_wait_and_complete(self):
        self.send("implement")
        self.send("tests")
        self.send("green", passed=True)
        self.send("review", reviewers=["deliver-correctness-reviewer"], verdict="NO_OBJECTIONS")
        self.assertEqual(self.state["step"], "gate_b")
        self.assertEqual(self.state["gates"]["gate_b"], "waiting")
        self.send("approve")
        sha = self.git("rev-parse", "HEAD")
        self.send("published", mr_id="99", pushed_sha=sha)
        self.send("ci", status="success", sha=sha)
        self.assertEqual(self.state["step"], "done")
        invalid = self.state.copy()
        del invalid["pushed_sha"]
        with self.assertRaisesRegex(ValueError, "missing_publication"):
            store.validate(invalid)
        if VALIDATOR:
            self.assertFalse(VALIDATOR.is_valid(invalid))

    def test_block_and_abort(self):
        self.send("implement")
        self.send("tests")
        for attempt in range(3):
            if attempt:
                self.send("implement")
            self.send("green", passed=False)
        self.assertEqual(self.state["step"], "blocked")
        self.send("abort")
        self.assertEqual(self.state["step"], "aborted")

    @unittest.skipUnless(VALIDATOR, "full Draft 2020-12 checks require the CI-only jsonschema dependency")
    def test_required_and_invalid(self):
        for name in STATE["required"]:
            with self.subTest(state_field=name):
                self.assertFalse(VALIDATOR.is_valid({k: v for k, v in self.state.items() if k != name}))
        for name in EVENT["required"]:
            with self.subTest(event_field=name):
                bad = deepcopy(self.state)
                del bad["journal"][0][name]
                self.assertFalse(VALIDATOR.is_valid(bad))
        for field, value in [("version", 1), ("mode", "other"), ("step", "publish"),
                             ("class", "major"), ("checksum", "not-a-digest"), ("journal", [])]:
            with self.subTest(field=field):
                self.assertFalse(VALIDATOR.is_valid({**self.state, field: value}))


@unittest.skipUnless(VALIDATOR, "requires the CI-only jsonschema dependency")
class ProfileSchema(Sandbox):
    def test_documented_profile(self):
        from deliver_engine import profile
        from unittest.mock import patch
        schema = json.loads((ROOT / "schemas/repository-profile.schema.json").read_text())
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema)
        guide = (ROOT / "docs/engine.md").read_text().split("## Repository profile", 1)[1]
        path = self.wt / ".deliver.yaml"
        path.write_text(guide.split("```yaml\n", 1)[1].split("```", 1)[0])
        with patch.object(profile, "FILE", path):
            parsed = profile.load()
            validator.validate(parsed)
            for override in (dict(base="-bad"), dict(required_checks=["a", "a"]),
                             dict(sensitive_paths=["a/../b"]), dict(auto_publish=True),
                             dict(local_checks=[dict(id="test", argv=["true"], required=False)])):
                candidate = dict(parsed, **override)
                self.assertFalse(validator.is_valid(candidate), override)
                path.write_text(json.dumps(candidate))
                with self.assertRaises(ValueError):
                    profile.load()
