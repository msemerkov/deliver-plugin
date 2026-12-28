"""Offline cross-language checks with synthetic rollouts and local Git fixtures."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from context_contract import ROOT, RUST
import test_metrics
import test_token_audit
from deliver_engine import metrics


def compare(test, root, *args, error=None):
    with tempfile.TemporaryDirectory() as tools:
        (Path(tools) / "git").symlink_to(shutil.which("git"))

        def run(cmd, env):
            p = subprocess.run([*cmd, *args], cwd=root, env=env, capture_output=True, timeout=10)
            test.assertEqual(p.returncode, 2 if error else 0, p.stderr)
            if error:
                test.assertFalse(p.stdout)
                test.assertIn(error, p.stderr.decode())
                return
            test.assertFalse(p.stderr)
            return json.loads(p.stdout)

        expected = run([ROOT / "bin/deliver-metrics"], None)
        actual = run([RUST, "metrics"], dict(os.environ, PATH=tools))
        test.assertEqual(actual, expected)
        return actual


class Audit(test_token_audit.TokenAudit):
    def test_manifest_filter_and_conflicts(self):
        self.write("manifest.json", self.spec)
        args = ["--token-manifest", self.manifest]
        self.assertEqual(
            compare(self, self.root, *args, "--until", "2026-01-01")["token_audit"]["flows"], []
        )
        compare(
            self, self.root, *args, "--usage", "missing", error="use --token-manifest separately"
        )
        self.write("manifest.json", dict(self.spec, states=["state", "state"]))
        compare(self, self.root, *args, error="duplicate flow")
        self.write("manifest.json", dict(self.spec, rollouts=[]))
        compare(self, self.root, *args, error="empty token manifest")

    def test_end_boundary_and_unknown_role(self):
        self.rollout(
            "test", "child", {"subagent": {"thread_spawn": {"agent_path": "/root/private"}}}, "20"
        )
        self.rollout("review", "child2", "vscode", "21")
        result = self.run_audit()
        self.assertEqual(result["roles"]["subagent_other"]["calls"], 1)
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual(result["totals"]["calls"], 3)

    def test_chronology(self):
        self.state["journal"][1]["at"] = "2026-01-01T11:00:00Z"
        self.write("state", self.state)
        with self.assertRaisesRegex(ValueError, "chronology"):
            self.run_audit()

    def run_audit(self):
        try:
            super().run_audit()
        except ValueError as exc:
            compare(self, self.root, "--token-manifest", self.manifest, error=str(exc))
            raise
        return compare(self, self.root, "--token-manifest", self.manifest)["token_audit"]


class Reports(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        subprocess.check_call(["git", "init", "-q", self.root])
        self.folder = self.root / ".git/deliver-metrics"

    def test_empty(self):
        self.assertEqual(compare(self, self.root)["groups"], [])

    def sample(self, flow="one", **kwargs):
        s = test_metrics.sample(flow, **kwargs)
        s["session_id"] = "private"
        metrics.record(s, self.folder)
        return s

    def write(self, *events):
        path = self.root / "data"
        path.write_text("".join(json.dumps(e) + "\n" for e in events))
        return path

    def test_summary(self):
        for i in range(1, 21):
            s = self.sample(str(i), seconds=i)
            if i <= 2:
                for e in s["journal"][:i]:
                    e["reason"] = "check_failed"
                metrics.record(s, self.folder)
        self.sample("open", step="green")
        self.sample("live", source="live")
        labels = {
            metrics.key("1"): dict(
                manual_interventions=2,
                attempts=4,
                recoveries=3,
                expected_match=1,
                tokens=123,
                cost_usd=1.25,
                clean=4,
                false_objections=1,
                defects=3,
                missed=2,
                lost_edits=1,
            )
        }
        report = compare(
            self,
            self.root,
            "--labels",
            self.write(labels),
            "--since=2026-01-01T11:00:00+01:00",
            "--until",
            "2026-01-02",
        )
        group = report["groups"][0]
        self.assertEqual(group["seconds"]["p95"], 19)
        self.assertEqual(group["recurring_failures"], {"check_failed": {"events": 3, "flows": 2}})
        self.assertEqual(compare(self, self.root, "--until", "2026-01-01T10:00:00Z")["groups"], [])
        self.assertNotIn("private", json.dumps(report))

    def test_read_only(self):
        self.sample()
        source = next(self.folder.glob("*.json"))
        before = source.read_bytes()
        compare(self, self.root)
        self.assertEqual(source.read_bytes(), before)
        link = self.folder / "other.json"
        link.symlink_to(source)
        p = subprocess.run([RUST, "metrics"], cwd=self.root, capture_output=True, timeout=10)
        self.assertEqual((p.returncode, p.stdout), (2, b""))
        self.assertTrue(link.is_symlink())
        self.assertEqual(source.read_bytes(), before)

    def test_separate_failure_groups(self):
        for flow, source in [("one", "live"), ("two", "fixture")]:
            s = self.sample(flow, source=source)
            for e in s["journal"]:
                e.update(type="ci", evidence=dict(status="failed", failure_kind="code"))
            metrics.record(s, self.folder)
        groups = compare(self, self.root)["groups"]
        self.assertEqual(len(groups), 2)
        for group in groups:
            self.assertEqual(group["recurring_failures"], {})
            self.assertEqual(group["failure_counts"], {"ci_code": 3})

    def test_invalid_labels(self):
        self.sample()
        for item, why in [
            (dict(recoveries=1), "invalid recoveries/attempts"),
            (dict(tokens=True), "invalid label value"),
            (dict(intervention=0, manual_interventions=1), "conflicting intervention"),
            (dict(tokens=2.1), "integer count required"),
            (dict(reason="secret"), "unknown label"),
            (dict(expected_match=2), "expected 0 or 1"),
        ]:
            compare(self, self.root, "--labels", self.write({metrics.key("one"): item}), error=why)

    def test_deltas(self):
        self.sample()
        a = dict(flow_id="one", event_id="a", at="2026-01-01T10:00:00Z", tokens=17, cost_usd=0.25)
        b = dict(flow_id="one", event_id="b", at="2026-01-01T10:01:10Z", tokens=4)
        file = self.write(a, b, a)
        group = compare(self, self.root, "--usage", file)["groups"][0]
        self.assertEqual(group["tokens"]["mean"], 21)
        self.assertEqual(group["cost_usd"]["n"], 0)
        for changes, why in [
            (dict(tokens=4), "conflicting usage event"),
            (dict(at="2025-01-01"), "outside flow window"),
            (dict(flow_id="unknown"), "unknown flow"),
            (dict(event_id=""), "invalid usage identity"),
        ]:
            compare(self, self.root, "--usage", self.write(a, dict(a, **changes)), error=why)

    def test_counters(self):
        state = self.sample()
        meta = dict(type="session_meta", payload=dict(id="private"))

        def sample(t, n):
            return dict(
                type="event_msg",
                timestamp="2026-01-01T10:" + t + "Z",
                payload=dict(type="token_count", info=dict(total_token_usage=dict(total_tokens=n))),
            )

        a, b, c = sample("00:00", 30), sample("01:10", 80), sample("01:11", 500)
        file = self.write(meta, a, b, c)
        args = ["--codex-rollout", file]
        self.assertEqual(compare(self, self.root, *args)["groups"][0]["tokens"]["mean"], 50)
        labels = self.root / "labels"
        labels.write_text(json.dumps({metrics.key("one"): dict(tokens=2)}))
        compare(self, self.root, *args, "--labels", labels, error="ambiguous usage sources")
        labels.write_text(
            json.dumps(dict(flow_id="one", event_id="a", tokens=30, at=a["timestamp"]))
        )
        compare(self, self.root, *args, "--usage", labels, error="ambiguous token sources")
        self.write(meta, b)
        self.assertEqual(compare(self, self.root, *args)["groups"][0]["tokens"]["n"], 0)
        self.write(meta, b, a)
        compare(self, self.root, *args, error="unordered Codex counters")
        self.write(meta, a, sample("00:02", 1))
        compare(self, self.root, *args, error="counter reset")
        self.write(meta, a, b)
        metrics.record(dict(state, flow_id="two"), self.folder)
        compare(self, self.root, *args, error="overlapping Codex flows")


class Projection(unittest.TestCase):
    _completion = test_metrics.Measurements._completion
    test_invalid_ci_evidence_and_completion = (
        test_metrics.Measurements.test_invalid_ci_evidence_and_completion
    )
    test_ci_cutoff_requires_nonempty_matching_sha = (
        test_metrics.Measurements.test_ci_cutoff_requires_nonempty_matching_sha
    )
    test_malformed_evidence_does_not_hide_other_events = (
        test_metrics.Measurements.test_malformed_evidence_does_not_hide_other_events
    )

    @classmethod
    def setUpClass(cls):
        import intake_contract

        cls.binary = intake_contract.crash_binary()

    def setUp(self):
        from unittest.mock import patch

        project = metrics.project

        def replay(state):
            p = subprocess.run(
                [self.binary, "--ignored", "--exact", "projection::replay", "--nocapture"],
                input=json.dumps(state),
                text=True,
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(p.returncode, 0, p.stderr)
            actual = json.loads(p.stdout.split("METRICS ")[1].splitlines()[0])
            try:
                expected = project(state)
            except ValueError:
                self.assertIn("Err", actual)
                raise
            self.assertEqual(actual, {"Ok": expected})
            return expected

        hook = patch.object(metrics, "project", replay)
        hook.start()
        self.addCleanup(hook.stop)

    def test_first_event_wins(self):
        state = test_metrics.sample("duplicate")
        event = state["journal"][1]
        event.update(type="published", source="operator", evidence=dict(intervention=True))
        state["journal"].append(dict(event, at="broken", reason="check_failed"))
        row = metrics.project(state)
        self.assertEqual(row["recorded_interventions"], 1)
        self.assertEqual(row["failures"], {})


if __name__ == "__main__":
    unittest.main()
