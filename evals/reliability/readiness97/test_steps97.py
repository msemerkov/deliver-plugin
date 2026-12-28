import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import steps97 as s
from quota97 import OfflineSource

HERE = Path(__file__).parent


def event(kind, **fields):
    return dict(method=kind, params=dict(threadId="thread", turnId="turn", **fields))


def usage(i, o):
    return dict(inputTokens=i, outputTokens=o, totalTokens=i+o, cachedInputTokens=0)


class Steps(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.agent = Mock()
        self.agent.events = []
        self.agent.rpc.return_value = dict(turn=dict(id="turn"))
        self.tool = dict(event("item/tool/call", tool=s.TOOL, arguments={}), id=0)
        self.events = [
            self.tool,
            event("thread/tokenUsage/updated", tokenUsage=dict(last=usage(177,14), total=usage(177,14))),
            event("item/completed", item=dict(type="agentMessage",text="P97OK")),
            event("thread/tokenUsage/updated", tokenUsage=dict(last=usage(205,7), total=usage(382,21))),
            event("turn/completed", turn=dict(id="turn", status="completed"))]
        self.agent.read.side_effect = lambda: self.events.pop(0)
        self.source = OfflineSource(7)
        self.book = s.Ledger.create(Path(tmp.name).resolve()/"book","subscription",quota=self.source)
        self.addCleanup(self.book.close)
        self.book.reserve("probe97",1,"management","probe",s.MODEL,"standard",34,5)
        self.book.finish("probe97","first",34,0,5)

    def invoke(self):
        return s.run(self.agent,self.book,"thread")

    def test_live_evidence_and_no_replay(self):
        self.assertEqual(self.invoke(),json.loads((HERE/"steps97.json").read_text()))
        self.assertEqual(self.source.reads,4)
        with self.assertRaises(s.Stop):
            self.invoke()
        self.agent.rpc.assert_called_once()
        self.agent.reply.assert_called_once_with(self.tool)

    def test_boundary_before_start(self):
        self.source.percent = 90
        with self.assertRaises(s.Stop):
            self.invoke()
        self.agent.rpc.assert_not_called()

    def test_boundary_before_tool_release(self):
        self.book.quota = Mock(side_effect=[self.source(), OfflineSource(90)()])
        with self.assertRaises(s.Stop):
            self.invoke()
        self.agent.reply.assert_not_called()
        self.assertEqual(self.book.report()["pending"],s.KEY)
        self.assertTrue(self.book.report()["stop"])

    def test_switched_account(self):
        self.book.quota = Mock(side_effect=[self.source(),(*self.source()[:3],"other")])
        with self.assertRaises(s.Stop):
            self.invoke()
        self.agent.reply.assert_not_called()

    def test_credits_appeared(self):
        obs = self.source()
        obs[0]["credits"]["has_credits"] = True
        self.book.quota = Mock(side_effect=[self.source(),obs])
        with self.assertRaises(s.Stop):
            self.invoke()
        self.agent.reply.assert_not_called()

    def test_after_turn(self):
        self.book.quota = Mock(side_effect=[self.source(), self.source(), OfflineSource(90)()])
        with self.assertRaises(s.Stop):
            self.invoke()
        self.assertEqual(self.book.report()["tokens"],442)
        self.assertIsNone(self.book.report()["pending"])
        self.assertTrue(self.book.report()["stop"])

    def test_wrong_total(self):
        self.events[3]["params"]["tokenUsage"]["total"] = usage(205,7)
        with self.assertRaises(s.Stop):
            self.invoke()
        self.assertTrue(self.book.report()["pending"])

    def test_parallel_call(self):
        self.events.insert(1,dict(self.tool,id=1))
        with self.assertRaises(s.Stop):
            self.invoke()
        self.agent.reply.assert_called_once()

    def test_retry(self):
        self.events.insert(0,event("error",willRetry=True))
        with self.assertRaises(s.Stop):
            self.invoke()
        self.agent.reply.assert_not_called()
        self.assertTrue(self.book.report()["stop"])

    def test_network_evidence(self):
        rows = list(map(json.loads,(HERE/"retries97.jsonl").read_text().splitlines()))
        self.assertEqual(len(rows),15)
        self.assertEqual([(r["posts"],r["reads"]) for r in rows[:2]],[(2,3),(1,2)])
        disabled = [r for r in rows[2:] if not r["retries"]]
        self.assertEqual({(r["fault"],r["step"]) for r in disabled},
                         {(f,n) for f in ("401","429","503","stream","disconnect") for n in (1,2)})
        for r in disabled:
            self.assertEqual(r["step"],r["posts"])
            self.assertEqual(r["step"],r["reads"])
            self.assertTrue(r["stop"])
            self.assertEqual(r["pending"],s.KEY)
        self.assertEqual({r["fault"] for r in rows if r["posts"]==3},{"503","disconnect"})
