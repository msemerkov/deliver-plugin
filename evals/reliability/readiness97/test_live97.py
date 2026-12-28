from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import live97 as live
import repository97 as repo
from quota97 import OfflineSource


class Live(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.channel = Mock()
        self.source = OfflineSource(89)
        self.channel.quota.side_effect = self.source
        self.channel.turn.return_value = ("id", (34, 0, 5))
        self.book = live.Ledger.create(Path(tmp.name).resolve()/"book", "subscription",
                                      quota=self.channel.quota)
        self.addCleanup(self.book.close)

    def test_once(self):
        result = live.probe(self.channel, self.book)
        self.assertEqual(result["tokens"], 39)
        self.assertEqual(self.source.reads, 2)
        with self.assertRaises(live.Stop):
            live.probe(self.channel, self.book)
        self.channel.turn.assert_called_once()

    def test_no_dispatch(self):
        self.source.percent = 90
        with self.assertRaises(live.Stop):
            live.probe(self.channel, self.book)
        self.channel.turn.assert_not_called()

    def test_after(self):
        self.channel.quota.side_effect = [self.source(), OfflineSource(90)()]
        with self.assertRaises(live.Stop):
            live.probe(self.channel, self.book)
        self.assertEqual(self.book.report()["tokens"], 39)
        self.assertTrue(self.book.report()["stop"])

    def test_post_account_change(self):
        self.channel.quota.side_effect = [self.source(), (*self.source()[:3], "changed")]
        with self.assertRaises(live.Stop):
            live.probe(self.channel, self.book)
        self.assertTrue(self.book.report()["stop"])

    def test_unknown_result_blocks_retry(self):
        self.channel.turn.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            live.probe(self.channel, self.book)
        self.assertTrue(self.book.report()["pending"])
        self.assertTrue(self.book.report()["stop"])

    def test_receipt(self):
        u = dict(inputTokens=34, cachedInputTokens=0, outputTokens=5, totalTokens=39)
        r = dict(total=u, last=u)
        self.assertEqual(live.receipt([r]), (34,0,5))
        for bad in ([], [r,r], [dict(total=u,last={})],
                    [dict.fromkeys(("last","total"),dict(u,totalTokens=38))]):
            with self.assertRaises(live.Stop):
                live.receipt(bad)


class Repository(unittest.TestCase):
    def setUp(self):
        self.data = {
            "": dict(id=1513698455, full_name=repo.REPO, private=True, visibility="private",
                     default_branch="main", archived=False, disabled=False),
            "/branches/main": dict(name="main", commit=dict(sha=repo.BASE), protected=False),
            "/collaborators": [dict(login="msemerkov")],
            "/actions/secrets": dict(total_count=0), "/actions/variables": dict(total_count=0),
            "/environments": dict(total_count=0), "/deployments": [], "/hooks": [],
            "/actions/permissions": dict(enabled=True, allowed_actions="selected"),
            "/actions/permissions/selected-actions": dict(patterns_allowed=[repo.CHECKOUT],
                                                         verified_allowed=False, github_owned_allowed=False),
            "/actions/permissions/workflow": dict(default_workflow_permissions="read",
                                                 can_approve_pull_request_reviews=False),
            "/actions/permissions/fork-pr-workflows-private-repos":
                dict(run_workflows_from_fork_pull_requests=False),
            "/actions/workflows": dict(total_count=1, workflows=[
                dict(path=".github/workflows/pilot97.yml", state="active")])}

    def test_preflight(self):
        self.assertFalse(repo.check(self.data.__getitem__)["protected"])
        for path, key, value in [("", "private", False), ("/actions/secrets","total_count",1),
                                 ("/actions/permissions/workflow","default_workflow_permissions","write"),
                                 ("/actions/permissions/selected-actions","patterns_allowed",["*"]),
                                 ("/actions/workflows","total_count",2)]:
            changed = dict(self.data)
            changed[path] = {**changed[path], key:value}
            with self.assertRaises(ValueError):
                repo.check(changed.__getitem__)

    def test_stale(self):
        def read(path):
            if path == "/hooks":
                self.data["/branches/main"]["commit"]["sha"] = "changed"
            return self.data[path]
        with self.assertRaises(ValueError):
            repo.check(read)
