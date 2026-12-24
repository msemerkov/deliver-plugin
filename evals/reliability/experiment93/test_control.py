"""Local dry runs only. Never fabricate a successful operator decision."""
from pathlib import Path
import json
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import control as c
from fixtures import CASES, QUEUE, ROOT, REF, grade, prepare, product


def event(name, tokens=10, model="fixture"):
    return dict(type="token_usage_record", timestamp="2026-12-23T12:00:00Z",
                payload=dict(response_id=name, thread_id="private", session_id="private",
                             root_turn_id="turn", model=model,
                             usage=dict(input_tokens=tokens-2, cached_input_tokens=2,
                                        output_tokens=2, total_tokens=tokens)))


class Control(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.tmp.name)/"prepared"
        c.command(cls.base, "init")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()/"trial"
        shutil.copytree(self.__class__.base, self.base)
        self.log = self.base/"usage"/"test.jsonl"
        self.append(dict(type="session_meta", payload=dict(id="private")))
        self.append(event("first"))
        self.policy = dict(limit=120, stop=100, model="fixture", caps=dict(plain=40, full=50, light=30))
        (self.base/"policy.json").write_text(json.dumps(self.policy))

    def append(self, item):
        with self.log.open("a") as stream:
            print(json.dumps(item), file=stream)

    def test_closed_by_default(self):
        (self.base/"policy.json").unlink()
        self.assertEqual(c.command(self.base, "status")["status"], "awaiting_policy")
        with self.assertRaises(FileNotFoundError):
            c.command(self.base, "start", QUEUE[0])
        self.assertFalse((self.base/"runs").exists())
        self.assertEqual(c.card(self.base, "02-full")["route"], "major/spec")
        self.assertEqual(c.card(self.base, "14-full")["route"], "minor/spec")
        self.assertEqual((len(QUEUE), len(set(QUEUE))), (13, 13))
        self.assertEqual({name[:2] for name in QUEUE if name.endswith("light")}, {"13", "14", "17"})

    def test_resume_and_stop(self):
        report = c.command(self.base, "start", QUEUE[0])
        self.assertEqual(report["card"]["end"], "gate_b")
        self.assertEqual(c.command(self.base, "status")["active"], QUEUE[0])
        for name in QUEUE[:2]:
            with self.assertRaises(ValueError):
                c.command(self.base, "start", name)
        self.append(event("second"))
        result = c.command(self.base, "sync")
        self.assertEqual(result["usage"]["total"], 20)
        self.assertNotIn("private", json.dumps(result))
        with self.assertRaises((ValueError, subprocess.CalledProcessError)):
            c.command(self.base, "finish", QUEUE[0], Path(report["card"]["path"]))
        stopped = c.command(self.base, "stop", QUEUE[0], reason="false_red")
        self.assertEqual(stopped["status"], "false_red")
        with self.assertRaises(ValueError):
            c.command(self.base, "start", QUEUE[1])

    def test_watch_and_sticky_stop(self):
        c.command(self.base, "start", QUEUE[0])
        with patch.object(c.time, "sleep", side_effect=lambda _: self.append(event("over", 90))):
            stopped = c.watch(self.base, QUEUE[0])
        self.assertEqual(stopped["status"], "budget_stop")
        self.assertEqual(stopped["remaining_to_stop"], 0)
        self.assertEqual(c.command(self.base, "sync")["status"], stopped["status"])
        self.assertEqual(c.command(self.base, "status")["next"], None)

    def test_budget_boundary(self):
        self.append(event("more", 60))
        self.assertEqual(c.command(self.base, "start", QUEUE[0])["status"], "insufficient_reserve")
        self.assertFalse((self.base/"runs").exists())

    def test_proposed_caps(self):
        policy = dict(limit=14_000_000, stop=12_000_000, model="fixture",
                      caps=dict(plain=200_000, light=750_000, full=1_400_000, major=2_600_000))
        c.validate(policy)
        self.assertEqual(sum(c.cap(policy, name) for name in QUEUE), 11_450_000)
        self.assertEqual(c.cap(policy, "14-full"), 1_400_000)
        self.assertEqual(c.cap(policy, "02-full"), 2_600_000)
        self.assertEqual(c.cap(policy, "02-plain"), 200_000)
        state = dict(policy=policy, ledger={}, active=dict(id="02-full", baseline=[], started=0), halt=None)
        for tokens, expected in [(1_400_000, None), (2_600_000, "attempt_budget_stop")]:
            state["ledger"]["k"] = ["x", "leader", tokens, 0, 0]
            c.limits(state, 1)
            self.assertEqual(state["halt"], expected)
        policy["caps"].pop("major")
        self.assertEqual(c.cap(policy, "02-full"), 1_400_000)

    def test_batch_stop_and_review(self):
        with patch.object(c, "QUEUE", ["14-plain", "02-full"]):
            path = self.base/"state.json"
            c.atomic(path, dict(json.loads(path.read_text()), queue=c.QUEUE))
            policy = dict(self.policy, checkpoint=dict(after="14-plain", stop=50))
            c.atomic(self.base/"policy.json", policy)
            card = c.command(self.base, "start", "14-plain")["card"]
            self.append(event("cost"))
            result = c.command(self.base, "finish", "14-plain", Path(card["path"]))
            self.assertEqual(result["status"], "review_required")
            self.assertIsNone(result["next"])
            with self.assertRaises(ValueError):
                c.command(self.base, "start", "02-full")
            self.assertEqual(c.command(self.base, "sync")["status"], "review_required")
            state = json.loads(path.read_text())
            with self.assertRaises(ValueError):
                c.command(self.base, "next-batch", "02-full", allowance=51)
            resumed = c.command(self.base, "next-batch", "02-full", allowance=50)
            self.assertEqual(resumed["next"], "02-full")
            self.assertEqual(resumed["remaining_to_checkpoint"], 50)
            self.assertEqual(resumed["usage"], result["usage"])
            with self.assertRaises(ValueError):
                c.command(self.base, "next-batch", "02-full", allowance=50)
            state.update(halt=None, ledger={"k":["x","leader",50,0,0]})
            c.limits(state, 1)
            self.assertEqual(state["halt"], "budget_stop")

    def test_attempt_cap(self):
        c.command(self.base, "start", QUEUE[0])
        self.append(event("worker", 30))
        self.assertEqual(c.command(self.base, "sync")["status"], "attempt_budget_stop")

    def test_timeout(self):
        with patch.object(c.time, "time", return_value=100):
            c.command(self.base, "start", QUEUE[0])
        with patch.object(c.time, "time", return_value=1900):
            self.assertEqual(c.command(self.base, "sync")["status"], "time_stop")

    def test_usage_integrity(self):
        self.append(event("first"))
        self.assertEqual(c.command(self.base, "sync")["usage"]["total"], 10)
        before = self.log.read_bytes()
        for bad in (event("first", 11), event("new", model="other"), event("negative", -5)):
            self.log.write_bytes(before)
            self.append(bad)
            with self.assertRaises(ValueError):
                c.command(self.base, "start", QUEUE[0])
        self.log.write_text(before.decode().replace("first", "replacement"))
        with self.assertRaises(ValueError):
            c.command(self.base, "start", QUEUE[0])
        self.assertFalse((self.base/"runs").exists())

    def test_frozen_grade(self):
        for case in CASES:
            with self.subTest(case=case):
                base = self.base/case
                expected = c.digest(base)
                candidate = self.base/("trial-"+case)
                shutil.copytree(base/"input", candidate)
                self.assertEqual(grade(base, case, candidate, expected),
                                 (False, "false_ci_success" if case == "02" else None))
                (candidate/product(case)).write_bytes(subprocess.check_output(
                    ["git", "show", REF+":"+product(case)], cwd=ROOT))
                self.assertEqual(grade(base, case, candidate, expected), (True, None))
                (base/"acceptance.py").write_text("")
                with self.assertRaises(ValueError):
                    grade(base, case, candidate, expected)

    def test_rejected_red_is_not_a_pass_or_a_retry(self):
        name = QUEUE[0]
        repo = Path(c.command(self.base, "start", name)["card"]["path"])
        candidate = repo/".agents/worktrees/sample"
        subprocess.run(["git", "worktree", "add", "-q", "--detach", candidate], cwd=repo, check=True)
        data = candidate/".agents/deliver"
        checks = data/"checks/flow/0/1"
        checks.mkdir(parents=True)
        c.atomic(data/"state.json", dict(mode="enforce", data_class="eval", host="codex",
                 main=str(repo), route="light", config={}, flow_id="flow", step="red", revision=0,
                 spec_order="tests-first", plugin_version="2.6.0", **{"class": "patch"}))
        path = self.base/"state.json"
        state = json.loads(path.read_text())
        state["active"].update(host="complete", reconciled=True)
        c.atomic(path, state)
        self.append(event("worker"))
        original = subprocess.check_output

        def output(args, **kwargs):
            if args[-1] == "evidence":
                return b'{"step":"red","flow_id":"flow"}'
            return original(args, **kwargs)

        with patch.object(subprocess, "check_output", output):
            with self.assertRaisesRegex(ValueError, "unverified RED"):
                c.command(self.base, "rejected-red", name, candidate)
            c.atomic(checks/"rejected.json", dict(step="red", reason="expected_failure_missing"))
            result = c.command(self.base, "rejected-red", name, candidate)
            self.assertFalse(result["last_result"]["passed"])
            self.assertFalse(result["last_result"]["graded"])
            self.assertEqual(result["last_result"]["usage"]["total"], 10)
            self.assertEqual(result["next"], QUEUE[1])
            with self.assertRaises(ValueError):
                c.command(self.base, "start", name)

    def test_false_ci_stops_queue(self):
        with patch.object(c, "QUEUE", ["02-plain", "02-full"]):
            state = self.base/"state.json"
            c.atomic(state, dict(json.loads(state.read_text()), queue=c.QUEUE))
            item = c.command(self.base, "start", "02-plain")["card"]
            self.append(event("worker"))
            result = c.command(self.base, "finish", item["id"], Path(item["path"]))
            self.assertEqual(result["status"], "false_ci_success")
            self.assertIsNone(result["next"])
            self.assertFalse(result["last_result"]["passed"])

    def test_plain_result_and_replay(self):
        # Restrict the synthetic queue to a single plain run, no Gate A or B.
        with patch.object(c, "QUEUE", ["14-plain"]):
            state = self.base/"state.json"
            c.atomic(state, dict(json.loads(state.read_text()), queue=c.QUEUE))
            item = c.command(self.base, "start", "14-plain")["card"]
            candidate = Path(item["path"])
            with self.assertRaises(ValueError):
                c.command(self.base, "finish", "14-plain", candidate)
            self.append(event("result"))
            result = c.command(self.base, "finish", "14-plain", candidate)
            self.assertEqual(result["status"], "complete")
            self.assertEqual(result["outside_attempts"], 10)
            self.assertEqual(result["groups"]["plain"]["passed"], 0)
            self.assertIsNone(result["groups"]["plain"]["tokens_per_success"])
            with self.assertRaises(ValueError):
                c.command(self.base, "finish", "14-plain", candidate)
