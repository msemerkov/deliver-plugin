"""Per-flow reliability reports with local, explicit usage inputs."""
import json
from pathlib import Path
import tempfile
import unittest

from test_metrics import metrics, sample


class Reliability(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name) / "measurements"
        self.path = Path(tmp.name) / "events.jsonl"
        self.state = dict(sample("task"), session_id="codex-session", plugin_version="2.2.0")
        metrics.record(self.state, self.directory)

    def write(self, *items):
        self.path.write_text("".join(json.dumps(item) + "\n" for item in items))

    def test_usage_per_task(self):
        item = dict(flow_id="task", event_id="u1", at="2026-01-01T10:00:15Z", tokens=3, cost_usd=.2)
        other = dict(item, event_id="u2", tokens=4)
        self.write(item, item, other)
        [g] = metrics.report(self.directory, usage=self.path)
        self.assertEqual(g["tokens"]["mean"], 7)
        self.assertEqual(g["cost_usd"]["mean"], .4)
        del other["cost_usd"]
        self.write(item, other)
        [g] = metrics.report(self.directory, usage=self.path)
        self.assertIsNone(g["cost_usd"]["mean"])
        for change in (dict(at="2025-12-01T00:00:00Z"), dict(flow_id="other"), dict(tokens=-1),
                       dict(tokens=6), dict(cost_usd=float("nan"))):
            self.write(item, dict(item, **change))
            with self.assertRaises(ValueError):
                metrics.report(self.directory, usage=self.path)

    def test_codex_rollout(self):
        def sample_at(time, n):
            return dict(timestamp="2026-01-01T" + time + "Z", type="event_msg", payload=dict(
                type="token_count", info=dict(total_token_usage=dict(total_tokens=n))))
        meta = dict(type="session_meta", payload=dict(id="codex-session"))
        base = sample_at("09:59:59", 110)
        self.write(meta, base, sample_at("10:00:20", 130), sample_at("10:00:45", 140),
                   sample_at("10:01:11", 300))
        [group] = metrics.report(self.directory, codex_rollout=self.path)
        self.assertEqual(group["tokens"]["mean"], 30)
        self.assertIsNone(group["cost_usd"]["mean"])
        self.assertNotIn("codex-session", next(self.directory.glob("*.json")).read_text())
        self.write(meta, base, sample_at("10:00:20", 5))
        with self.assertRaisesRegex(ValueError, "reset"):
            metrics.report(self.directory, codex_rollout=self.path)
        metrics.record(dict(self.state, flow_id="task2"), self.directory)
        with self.assertRaisesRegex(ValueError, "overlapping"):
            metrics.report(self.directory, codex_rollout=self.path)
        self.assertIsNone(metrics.project(dict(self.state, session_changed=True))["session_hash"])

    def test_stages_and_versions(self):
        self.state["journal"][1].update(type="approve", source="operator")
        self.state["journal"][2].update(type="published", source="operator")
        metrics.record(self.state, self.directory)
        metrics.record(sample("old"), self.directory)
        labels = {metrics.key("task"): {"manual_interventions": 3}}
        current, previous = metrics.report(self.directory, labels)
        self.assertEqual(previous["plugin_version"], "unknown")
        self.assertEqual(current["plugin_version"], "2.2.0")
        self.assertEqual(current["stage_seconds"]["gate_b"]["mean"], 60)
        self.assertEqual(current["stage_seconds"]["publish"]["mean"], 10)
        self.assertEqual(current["seconds"]["mean"], 10)
        self.assertEqual(current["recorded_interventions"]["mean"], 1)
        self.assertEqual(current["manual_interventions"]["mean"], 3)
        self.assertEqual(current["intervention"]["rate"], 1)

    def test_repeated_stages_and_intervention_deduplication(self):
        journal = self.state["journal"]
        journal.insert(2, dict(event_id="pause", type="published", source="operator",
                               at="2026-01-01T10:01:05Z", next_step="publish"))
        journal.append(journal[2])
        row = metrics.project(self.state)
        self.assertEqual(row["recorded_interventions"], 1)
        self.assertEqual(row["stage_seconds"]["publish"], 10)

    def test_recurring_categories(self):
        self.state["journal"][2].update(type="ci", evidence=dict(status="failed", failure_kind="flaky"))
        metrics.record(self.state, self.directory)
        self.assertEqual(metrics.report(self.directory)[0]["recurring_failures"], {})
        metrics.record(dict(self.state, flow_id="another"), self.directory)
        self.assertEqual(metrics.report(self.directory)[0]["recurring_failures"],
                         {"ci_flaky": dict(flows=2, events=2)})

    def test_sync_cutoff(self):
        state = sample("late", 5, "ci")
        state.update(step="done", pushed_sha="a"*40, revision=4)
        state["journal"][-1]["type"] = "published"
        state["journal"].append(dict(event_id="4", type="sync_ci", next_step="done",
            at="2026-01-02T10:01:30Z", evidence=dict(status="success", sha="a"*40,
                                                     completed_at="2026-01-01T10:01:20Z")))
        row = metrics.project(state)
        self.assertEqual(row["stage_seconds"]["ci"], 15)
        self.assertEqual(row["seconds"], 20)
