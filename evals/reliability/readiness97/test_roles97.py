"""Role boundaries and transactional mode changes in offline pilot 97."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import batch97
import gate97
import roles97
import suite97


class Authors(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name).resolve()/"work"
        (self.work/"deliver_engine").mkdir(parents=True)
        for name in suite97.MODULES + ["checks.py"]:
            (self.work/name).write_text("original")
        self.test = "test_01.py"
        self.product = "deliver_engine/token_audit.py"
        self.state = dict(route="light", step="red", revision=1, flow_id="one",
                          config=dict(product=[self.product], tests=[self.test]))
        reader = patch.object(gate97,"read",return_value=self.state)
        reader.start()
        self.addCleanup(reader.stop)

    def transfer(self, respond, role="tests", decide=batch97.replay):
        return roles97.transfer(self.work,"01","light",role,respond,decide)

    def reply(self, request, files):
        self.assertEqual(set(files), set(suite97.MODULES + ["checks.py", self.test]))
        return json.dumps(dict(request,content="edited")).encode()

    def test_scoped_edits(self):
        self.transfer(self.reply)
        self.assertEqual((self.work/self.product).read_text(),"original")
        self.state.update(step="implement",revision=2)
        self.transfer(self.reply,"implementation")
        for name in (self.test,self.product):
            self.assertEqual((self.work/name).read_text(),"edited")
            self.assertEqual((self.work/name).stat().st_mode & 0o777,0o644)

    def test_invalid_replies(self):
        for changed in (dict(path=self.product),dict(path="../x"),dict(binding="stale"),
                        dict(role="implementation"),dict(content=""),dict(content="a\0"),
                        dict(content="x"*65537),dict(extra=True)):
            def wrong(request, files):
                return json.dumps({**request,"content":"edited",**changed}).encode()
            with self.subTest(field=next(iter(changed))), self.assertRaises(ValueError):
                self.transfer(wrong)
        with self.assertRaisesRegex(ValueError,"duplicate"):
            self.transfer(lambda r,f: self.reply(r,f)[:-1]+b',"content":"edited"}')
        self.assertFalse((self.work/self.test).exists())

    def test_stale_reply(self):
        def changed(request, files):
            self.state["revision"] += 1
            return self.reply(request, files)
        with self.assertRaisesRegex(ValueError,"stale"):
            self.transfer(changed)
        def mutated(request, files):
            (self.work/self.product).write_text("modified")
            return self.reply(request,files)
        with self.assertRaisesRegex(ValueError,"baseline"):
            self.transfer(mutated)
        self.assertFalse((self.work/self.test).exists())

    def test_rejection_and_wrong_step(self):
        with self.assertRaisesRegex(ValueError,"rejected"):
            self.transfer(self.reply,decide=lambda plan:"reject")
        with self.assertRaisesRegex(ValueError,"phase"):
            self.transfer(self.reply,"implementation")
        self.assertFalse((self.work/self.test).exists())

    def test_rollback_after_replacement(self):
        def fail(label):
            if label == "apply:"+self.test:
                self.assertEqual((self.work/self.test).stat().st_mode & 0o777, 0o644)
                raise InterruptedError()
        with patch.object(batch97,"checkpoint",fail), self.assertRaises(InterruptedError):
            self.transfer(self.reply)
        self.assertFalse((self.work/self.test).exists())
        self.assertFalse((self.work/".agents/batch97/pending").exists())
