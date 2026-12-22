"""Offline Codex response import fixtures."""
import json
from pathlib import Path
import tempfile
import unittest

import harness
from deliver_engine.token_audit import audit


class TokenAudit(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.manifest = self.root / "manifest.json"
        self.spec = dict(states=["state"], rollouts=["main", "test", "review", "guardian", "main"])
        self.state = dict(session_id="secret", flow_id="private", host="codex", route="spec",
                          mode="enforce", data_class="fixture", plugin_version="2.4.0", revision=2,
                          spec_order="code-first", step="done", pushed_sha="sha", journal=[
                              dict(event_id="0", at="2026-01-01T10:00:00Z", next_step="implement"),
                              dict(event_id="1", at="2026-01-01T10:00:10Z", next_step="ci", type="published"),
                              dict(event_id="2", at="2026-01-01T10:00:40Z", next_step="done", type="sync_ci",
                                   evidence=dict(sha="sha", status="success", completed_at="2026-01-01T10:00:20Z"))])
        self.state["class"] = "minor"
        self.write("state", self.state)
        self.rollout("main", "secret", "vscode", "05")
        self.rollout("test", "child", {"subagent": {"thread_spawn": {"agent_path": "/root/test007"}}}, "09")
        self.rollout("review", "child2", {"subagent": {"thread_spawn": {"agent_path": "/root/review007"}}}, "10")
        self.rollout("guardian", "guard", {"subagent": {"other": "guardian"}}, "19")

    def write(self, name, *rows):
        (self.root / name).write_text("".join(json.dumps(r)+"\n" for r in rows))

    def rollout(self, name, tid, source, second, *, session="secret", response=None, turn="turn", cached=60):
        self.write(name,
                   dict(type="session_meta", payload=dict(id=tid, source=source)),
                   dict(type="response_item", payload=dict(type="function_call", name="exec", arguments="private")),
                   dict(type="token_usage_record", timestamp=f"2026-01-01T10:00:{second}Z",
                        payload=dict(response_id=response or tid, root_turn_id=turn,
                                     thread_id=tid, session_id=session,
                                     usage=dict(input_tokens=100, cached_input_tokens=cached, output_tokens=10))))

    def run_audit(self):
        self.write("manifest.json", self.spec)
        return audit(self.manifest)

    def test_exact_import(self):
        result = self.run_audit()
        self.assertNotIn("private", json.dumps(result))
        self.assertNotIn("secret", json.dumps(result))
        self.assertEqual(result["totals"], dict(calls=4, total_tokens=440, input_tokens=400,
                                              cached_input_tokens=240, uncached_input_tokens=160, output_tokens=40))
        self.assertEqual(set(result["roles"]), {"main", "tester", "reviewer", "auto_review"})
        flow = result["flows"][0]
        self.assertEqual(flow["tools"]["exec"]["calls"], 4)
        self.assertEqual(flow["stages"]["ci"]["calls"], 2)

    def test_parse_timestamps_and_other_session(self):
        self.rollout("test", "child", "vscode", "20.846")
        self.rollout("review", "child2", "vscode", "11", session="other")
        self.assertEqual(self.run_audit()["totals"]["calls"], 2)

    def test_conflict(self):
        self.rollout("test", "child", "vscode", "10", response="secret")
        with self.assertRaisesRegex(ValueError, "conflicting"):
            self.run_audit()

    def test_turn_mismatch_and_invalid_counters(self):
        self.rollout("guardian", "guard", {"subagent": {"other": "guardian"}}, "15", turn="other")
        with self.assertRaisesRegex(ValueError, "unbound"):
            self.run_audit()
        self.rollout("guardian", "guard", "vscode", "15", cached=101)
        with self.assertRaisesRegex(ValueError, "counters"):
            self.run_audit()

    def test_compare_like_for_like(self):
        prior = dict(self.state, plugin_version="2.3.0", session_id="earlier", flow_id="old")
        self.write("old", prior)
        self.rollout("earlier", "earlier", "vscode", "02", session="earlier")
        self.spec["states"].append("old")
        self.spec["rollouts"].append("earlier")
        current = self.run_audit()["versions"][-1]
        self.assertEqual(current["baseline"], "2.3.0")
        self.assertEqual(current["mean_change_percent"]["total_tokens"], 300)
        self.write("old", dict(prior, route="light"))
        self.assertTrue(all("baseline" not in v for v in self.run_audit()["versions"]))
        self.write("old", dict(prior, session_id="secret"))
        with self.assertRaisesRegex(ValueError, "overlapping"):
            self.run_audit()
