"""Local gateway request accounting. Tests never invoke a CLI or HTTP client."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import budget97
import contract97
import gateway97
import quota97
import timing97


class Gateway(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = quota97.OfflineSource(89)
        self.book = budget97.Ledger.create(Path(tmp.name).resolve()/"book","subscription",quota=self.source)
        self.addCleanup(self.book.close)
        self.timer = timing97.Attempt()
        frames = contract97.request_frames("tests",dict(binding="a"*64),{"task.md":"task"},"fake")
        self.job = dict(pair="01",arm="light",role="tests",key="request",rpc=frames)
        self.attempt = gateway97.Attempt(self.book,self.timer,self.job,None)
        self.attempt.thread = "thread"
        self.book.reserve("request",1,"light","tests",budget97.MODEL,"standard",300000,300000)
        inputs = [dict(type="message",id=str(i),role="user" if i==3 else "developer",
                       content=[dict(type="input_text",text=text)],
                       internal_chat_message_metadata_passthrough=dict(turn_id="turn"))
                  for i,text in enumerate([contract97.BASE,contract97.BASE,contract97.ROLES["tests"],
                                            frames[1]["params"]["input"][0]["text"]])]
        self.doc = dict(model=budget97.MODEL,parallel_tool_calls=False,store=False,stream=True,
                        tool_choice="auto",reasoning=dict(effort="medium",context="all_turns"),
                        text=dict(verbosity="low"),include=["reasoning.encrypted_content"],
                        prompt_cache_key="thread",client_metadata=dict(thread_id="thread",turn_id="turn"),
                        input=inputs)

    def send(self):
        self.attempt.admit(json.dumps(self.doc).encode())

    def test_one_admission(self):
        self.send()
        self.assertEqual(self.attempt.turn,"turn")
        with self.assertRaisesRegex(budget97.Stop,"duplicate"):
            self.send()
        self.assertEqual(self.source.reads,3)
        self.assertEqual(self.attempt.admitted,1)
        self.assertEqual(self.book.report()["tokens"],600000)

    def test_quota_changed_after_reserving(self):
        self.source.percent = 90
        with self.assertRaisesRegex(budget97.Stop,"window"):
            self.send()
        self.assertEqual(self.attempt.admitted,0)

    def test_settled_receipt(self):
        self.book.finish("request","response",80,20,10)
        with self.assertRaisesRegex(budget97.Stop,"unreserved"):
            self.send()

    def test_wrong_role(self):
        self.job["role"] = "reviewer"
        with self.assertRaisesRegex(budget97.Stop,"foreign reservation"):
            self.send()

    def test_reject_live_source(self):
        with patch.object(self.book,"quota",lambda: self.fail("unexpected account lookup")), \
                self.assertRaisesRegex(budget97.Stop,"offline quota"):
            gateway97.Attempt(self.book,self.timer,self.job,None)

    def test_full_request_budget(self):
        size = len(json.dumps(self.doc).encode()) + contract97.FRAMING_BYTES + contract97.OUTPUT_BYTES
        with patch.object(contract97,"CONTEXT_BYTES",size-1),self.assertRaisesRegex(budget97.Stop,"context"):
            self.send()
        self.assertEqual(self.attempt.admitted,0)

    def test_foreign_content_or_model(self):
        for changed in (dict(model="other"),dict(store=True),dict(tools=[]),
                        dict(prompt_cache_key="foreign"),dict(input=self.doc["input"][:-1])):
            with self.subTest(change=next(iter(changed))),self.assertRaises(budget97.Stop):
                gateway97.validate(json.dumps(dict(self.doc,**changed)).encode(),
                                   self.job["rpc"],"thread",[300000,300000])
        self.doc["input"][-1]["content"][0]["text"] = "different task"
        with self.assertRaisesRegex(budget97.Stop,"changed role input"):
            self.send()

    def test_refuse_live_source_before_reserving(self):
        import exchange97
        with patch.object(self.book,"quota",lambda: self.fail("unexpected account lookup")), \
                self.assertRaisesRegex(budget97.Stop,"offline quota"):
            exchange97.exchange(self.book,self.timer,"01","light","tests",{}, {},gateway=object())

    def test_invalid_retry_override(self):
        for retries in (True,2,-1,"1"):
            with self.assertRaises(budget97.Stop):
                gateway97.Loopback(Path("unused"),retries=retries)
