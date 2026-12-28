import unittest
from unittest.mock import patch
import time
import quota97
from budget97 import Stop, subscription


class Snapshot(unittest.TestCase):
    def setUp(self):
        self.now = int(time.time())
        self.window = dict(usedPercent=5, resetsAt=self.now+3600, windowDurationMins=10080)
        self.limits = dict(planType="prolite", limitId="codex", spendControlReached=False,
                           primary=self.window, credits=dict(hasCredits=False, unlimited=False))
        self.raw = dict(accountId="sensitive", ordinaryUsageAllowed=True, rateLimits=self.limits)


class Account(Snapshot):
    def test_operator(self):
        with patch.object(quota97, "query", return_value=self.raw):
            self.assertEqual(quota97.preflight(None)["admission"], "blocked")
            obs = quota97.preflight(None, True)
            self.assertFalse(obs["live_transport"])
            self.assertNotIn("sensitive", str(obs))

    def test_authority(self):
        for info in (dict(self.raw, ordinaryUsageAllowed=None), dict(self.raw, ordinaryUsageAllowed=False),
                     dict(self.raw, rateLimits=dict(self.limits, spendControlReached=True)),
                     dict(self.raw, rateLimits=dict(self.limits, rateLimitReachedType="quota")),
                     dict(self.raw, rateLimitsByLimitId={"codex":dict(self.limits,
                          secondary=dict(self.window,usedPercent=90))})):
            with self.assertRaises(Stop):
                subscription(quota97.normalize(info), self.now, True, self.now)

    def test_threshold(self):
        for percent in (89,90,100):
            self.window["usedPercent"] = percent
            if percent < 90:
                subscription(quota97.normalize(self.raw), self.now, True, self.now)
            else:
                with self.assertRaises(Stop):
                    subscription(quota97.normalize(self.raw), self.now, True, self.now)


class Admission(Snapshot):
    def setUp(self):
        super().setUp()
        import tempfile
        from pathlib import Path
        from budget97 import Ledger
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "book"
        self.reader = quota97.Source(None, reload_off=True)
        self.book = Ledger.create(self.root, "subscription", quota=self.reader)
        self.addCleanup(self.book.close)

    def send(self, key, arm="light"):
        from budget97 import MODEL
        self.book.reserve(key, 1, arm, "reviewer", MODEL, "standard", 100, 10)
        self.book.finish(key, key, 80, 20, 10)

    def test_unknown_account(self):
        with patch.object(quota97, "query", return_value=dict(self.raw, accountId=" ")):
            self.assertEqual(quota97.preflight(None, True)["admission"], "blocked")
            with self.assertRaises(Stop):
                self.send("a")
        self.assertEqual(self.book.report()["tokens"], 0)

    def test_missing_source(self):
        self.book.quota = None
        with self.assertRaises(Stop):
            self.send("a")
        self.assertIsNotNone(self.book.report()["stop"])

    def test_second_request_hits_threshold(self):
        high = dict(self.raw, rateLimits=dict(self.limits, primary=dict(self.window, usedPercent=90)))
        with patch.object(quota97, "query", side_effect=[self.raw, high]) as read:
            self.send("a")
            with self.assertRaises(Stop):
                self.send("b", "full")
            with self.assertRaises(Stop):
                self.send("c")
        self.assertEqual(read.call_count, 2)
        self.assertEqual(self.book.report()["tokens"], 90)

    def test_failed_observation(self):
        with patch.object(quota97, "query", side_effect=[self.raw, TimeoutError()]):
            self.send("a")
            with self.assertRaises(Stop):
                self.send("b","management")
        self.assertIsNotNone(self.book.report()["stop"])

    def test_other_account_after_restart(self):
        from budget97 import Ledger
        with patch.object(quota97, "query", side_effect=[self.raw, dict(self.raw, accountId="other")]):
            self.send("a")
            self.book.close()
            with Ledger(self.root, quota=self.reader) as self.book:
                with self.assertRaises(Stop):
                    self.send("b")
        self.assertNotIn("sensitive", (self.root / "ledger.json").read_text())
