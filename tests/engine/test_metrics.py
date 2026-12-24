from copy import deepcopy
import json
import os
from unittest.mock import patch
from pathlib import Path
import subprocess
import tempfile
import unittest
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from deliver_engine import metrics


def sample(flow, seconds=10, step="done", source="fixture"):
    def event(n, minute, sec, nxt):
        return dict(event_id=str(n), next_step=nxt, at=f"2026-01-01T10:{minute:02d}:{sec:02d}Z",
                    reason="/private/token", payload="sensitive data")
    return dict(flow_id=flow, host="codex", route="light", mode="enforce", data_class=source,
                step=step, revision=3, journal=[
                    event(1, 0, 0, "gate_b"), event(2, 1, 0, "publish"), event(3, 1, seconds, step)])


class Measurements(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name) / "common" / "deliver-metrics"

    def test_project_and_repeat(self):
        state = sample("private-user")
        metrics.record(state, self.directory)
        first = metrics.report(self.directory)
        state["journal"].append(state["journal"][1])
        metrics.record(state, self.directory)
        self.assertEqual(metrics.report(self.directory), first)
        self.assertEqual(first[0]["seconds"]["mean"], 10)
        state.clear()
        [file] = self.directory.glob("*.json")
        self.assertNotIn("sensitive", file.read_text())
        self.assertNotIn("private", file.read_text())
        self.assertNotIn("private", file.name)
        self.assertEqual(metrics.report(self.directory), first)

    def test_late_ci_sync_uses_forge_completion(self):
        state = sample("late", 5, "ci")
        state.update(step="done", pushed_sha="a"*40, revision=4)
        state["journal"][-1]["type"] = "published"
        state["journal"].append(dict(event_id="4", type="ci", next_step="done",
            at="2026-01-02T10:01:30Z", evidence=dict(status="success", sha="a"*40,
                                                     completed_at="2026-01-01T10:01:20Z")))
        metrics.record(state, self.directory)
        metrics.record(state, self.directory)
        [group] = metrics.report(self.directory)
        self.assertEqual(group["status"], {"done": 1})
        self.assertEqual(group["seconds"]["mean"], 20)
        state["journal"][-1]["evidence"]["sha"] = "b"*40
        self.assertEqual(metrics.project(state)["seconds"], 86430)

    def test_ci_cutoff_requires_nonempty_matching_sha(self):
        sha = "a"*40
        cases = [
            ("missing", {}, {}),
            ("missing pushed", {}, {"sha": sha}),
            ("missing observed", {"pushed_sha": sha}, {}),
            ("different", {"pushed_sha": sha}, {"sha": "b"*40}),
        ]
        for value in ("", "  ", None, 123):
            cases.append((repr(value), {"pushed_sha": value}, {"sha": value}))
        for kind in ("ci", "sync_ci"):
            for label, pushed, observed in cases:
                with self.subTest(kind=kind, case=label):
                    state = sample("late", 5, "ci")
                    state.update(step="done", revision=4, **pushed)
                    state["journal"][-1]["type"] = "published"
                    state["journal"].append(dict(
                        event_id="4", type=kind, next_step="done", at="2026-01-02T10:01:30Z",
                        evidence=dict(status="success", completed_at="2026-01-01T10:01:20Z",
                                      **observed)))
                    original = deepcopy(state)
                    row = metrics.project(state)
                    self.assertEqual(row["seconds"], 86430)
                    self.assertEqual(row["stage_seconds"]["ci"], 86425)
                    self.assertEqual(row["updated"], "2026-01-02T10:01:30+00:00")
                    self.assertEqual(state, original)

    def _completion(self, kind, evidence):
        state = sample("late", 5, "ci")
        state.update(step="done", revision=4, pushed_sha="a"*40)
        state["journal"][-1]["type"] = "published"
        state["journal"].append(dict(event_id="4", type=kind, next_step="done",
                                     at="2026-01-02T10:01:30Z", evidence=evidence))
        original = deepcopy(state)
        row = metrics.project(state)
        self.assertEqual(state, original)
        return row["seconds"], row["stage_seconds"]["ci"], row["updated"]

    def test_invalid_ci_evidence_and_completion(self):
        for kind in ("ci", "sync_ci"):
            observed = (86430, 86425, "2026-01-02T10:01:30+00:00")
            for value in (None, [], ["bad"], {}, True, 20, "bad"):
                with self.subTest(kind=kind, evidence=value):
                    self.assertEqual(self._completion(kind, value), observed)
            for value in (None, [], ["bad"], {}, True, 20, "", "invalid", "2026-01-02",
                          "2026-02-30T10:01:20Z", "2026-01-01T10:01:20+00:60",
                          "2026-01-01X10:01:20Z", "0001-01-01T00:00:00+01:00"):
                with self.subTest(kind=kind, completed_at=value):
                    evidence = dict(status="success", sha="a"*40, completed_at=value)
                    self.assertEqual(self._completion(kind, evidence), observed)
            with self.subTest(kind=kind, case="offset"):
                evidence = dict(status="success", sha="a"*40,
                                completed_at="2026-01-01T11:01:20.500+01:00")
                self.assertEqual(self._completion(kind, evidence),
                                 (20.5, 15.5, "2026-01-01T10:01:20.500000+00:00"))

    def test_malformed_evidence_does_not_hide_other_events(self):
        state = sample("mixed")
        first, second, last = state["journal"]
        first.update(type="ci", evidence=None, reason="check_failed")
        second.update(type="sync_ci", evidence=dict(status="failed", failure_kind="code",
                                                     intervention=True))
        last.update(type="published", source="operator", evidence=[])
        row = metrics.project(state)
        self.assertEqual(row["failures"], {"check_failed": 1, "ci_code": 1})
        self.assertEqual(row["recorded_interventions"], 2)
        last.update(source="engine")
        self.assertEqual(metrics.project(state)["recorded_interventions"], 1)
        last["at"] = "broken"
        with self.assertRaises(ValueError):
            metrics.project(state)

    def test_ratios(self):
        labels = {}
        for i in range(1, 21):
            metrics.record(sample(str(i), i), self.directory)
        labels[metrics.key("1")] = dict(unapproved_publish=1, false_ci_success=2,
             duplicate_effect=3, lost_edits=4, attempts=2, recoveries=1, expected_match=1,
             intervention=1, defects=4, missed=1, clean=3, false_objections=1, tokens=50, cost_usd=.01)
        labels[metrics.key("2")] = dict(attempts=1, recoveries=1, expected_match=0, intervention=0,
                                        tokens=30, cost_usd=.03)
        [g] = metrics.report(self.directory, labels)
        self.assertEqual(g["n"], 20)
        for k, count in zip(metrics.CRITICAL, [1, 2, 3, 4]):
            self.assertEqual(g["critical"][k], dict(count=count, n=1))
        for k, x, n in [("recovery", 2, 3), ("correctness", 1, 2), ("intervention", 1, 2),
                        ("missed", 1, 4), ("false_objections", 1, 3)]:
            self.assertEqual(g[k], dict(count=x, n=n, rate=x/n))
        self.assertEqual(g["seconds"], dict(n=20, mean=10.5, p50=10, p95=19))
        self.assertEqual(g["tokens"], dict(n=2, mean=40, p50=30, p95=50))
        self.assertEqual(g["cost_usd"], dict(n=2, mean=.02, p50=.01, p95=.03))

    def test_no_data_and_period(self):
        self.assertEqual(metrics.report(self.directory), [])
        for i, step in enumerate(["blocked", "aborted", "green"]):
            metrics.record(sample(str(i), step=step), self.directory)
        metrics.record(sample("live", source="live"), self.directory)
        now = metrics.utc("2026-01-01T10:00:00Z")
        fixture, live = metrics.report(self.directory, since=now, now=now)
        self.assertEqual(fixture["status"], dict(open=1, blocked=1, aborted=1))
        self.assertEqual(live["status"], dict(done=1))
        self.assertIsNone(fixture["recovery"]["rate"])
        self.assertIsNone(fixture["seconds"]["mean"])
        self.assertEqual(metrics.report(self.directory, until=now), [])
        late = metrics.report(self.directory, now=metrics.utc("2026-01-02T10:00:00Z"))
        self.assertEqual(late[0]["status"]["stale"], 1)

    def test_invalid_annotations(self):
        for labels in [dict(attempts=0, recoveries=2), dict(missed=1), dict(cost_usd=-1),
                       dict(expected_match=2), dict(reason="do not store")]:
            with self.assertRaises(ValueError):
                metrics.validate_labels(labels)

    @patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
    def test_metrics_survive_worktree_removal(self):
        main = self.directory.parent.parent / "repo"
        wt = main.parent / "linked"
        subprocess.run(["git", "init", "-q", "-b", "main", main], check=True)

        def git(*args):
            subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=t@example.org",
                            "-c", "commit.gpgsign=false", *args], cwd=main, check=True)

        git("commit", "-q", "--allow-empty", "-m", "root")
        git("worktree", "add", "-q", "--detach", wt)
        common = subprocess.check_output(["git", "rev-parse", "--git-common-dir"],
                                         cwd=wt, text=True).strip()
        metrics.record(sample("private"), wt / common / "deliver-metrics")
        git("worktree", "remove", wt)
        cli = Path(__file__).resolve().parents[2] / "bin/deliver-metrics"
        output = json.loads(subprocess.check_output([sys.executable, cli], cwd=main))
        self.assertEqual(output["groups"][0]["status"], {"done": 1})
