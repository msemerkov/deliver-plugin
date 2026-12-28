import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import routes97 as r

HERE = Path(__file__).parent


class Routes(unittest.TestCase):
    def ledger(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = r.OfflineSource(89)
        book = r.Ledger.create(Path(tmp.name).resolve()/"book","subscription",quota=self.source)
        self.addCleanup(book.close)
        return book

    def test_reserved_before_every_turn(self):
        book = self.ledger()
        for arm in ("light","full"):
            model = Mock()
            route = r.Route(book,arm,model)
            for name in route.plan:
                def reply(thread,prompt):
                    row = book.data["calls"][book.report()["pending"]]
                    self.assertEqual(row["arm"],arm)
                    self.assertEqual(row["upper"],[r.BOUND,r.BOUND])
                    self.assertEqual(row["tokens"],2*r.BOUND)
                    self.assertEqual(book.load(),book.data)
                    return book.report()["pending"], (11,3,7), [r.TASKS[name][2]]
                model.complete.side_effect = reply
                route.step(name)
            self.assertEqual(route.result()["route_tokens"],18*len(route.plan))
            with self.assertRaises(r.Stop):
                r.Route(book,arm,model)
        self.assertEqual(self.source.reads,42)
        self.assertEqual(book.report()["tokens"],21*18)

    def test_stop_before_every_stage(self):
        for arm in ("light","full"):
            for index in range(len(r.sequence(arm))):
                book = self.ledger()
                route = r.Route(book,arm)
                for name in route.plan[:index]:
                    route.step(name)
                self.source.percent = 90
                route.model = Mock()
                with self.assertRaises(r.Stop):
                    route.step(route.plan[index])
                route.model.complete.assert_not_called()
                self.assertEqual(book.report()["tokens"],90*index)
                self.assertIsNone(book.report()["pending"])
                self.assertTrue(book.report()["stop"])
                book.close()

    def test_budget_includes_other_roles(self):
        from budget97 import CAPS
        for arm in ("light","full"):
            book = self.ledger()
            spent = CAPS[arm]-2*r.BOUND+1
            book.reserve("other",1,arm,"reviewer",r.MODEL,"standard",spent-1,1)
            book.finish("other","first",spent-1,0,1)
            model = Mock()
            with self.assertRaises(r.Stop):
                r.Route(book,arm,model).step("intake")
            model.complete.assert_not_called()
            self.assertEqual(book.report()["stop"],"arm tokens")

    def test_unknown_usage_after_dispatch(self):
        book = self.ledger()
        model = Mock()
        model.complete.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            r.Route(book,"full",model).step("intake")
        self.assertEqual(book.report()["tokens"],2*r.BOUND)
        self.assertTrue(book.report()["stop"])
        with self.assertRaises(r.Stop):
            r.Route(book,"light",model)
        model.complete.assert_called_once()

    def test_charge_wrong_answer(self):
        book = self.ledger()
        model = Mock()
        model.complete.return_value = ("id",(11,0,5),["wrong"])
        with self.assertRaises(r.Stop):
            r.Route(book,"full",model).step("intake")
        self.assertEqual(book.report()["tokens"],16)
        self.assertTrue(book.report()["stop"])

    def test_stop_after_answer(self):
        book = self.ledger()
        book.quota = Mock(side_effect=[self.source(),r.OfflineSource(90)()])
        with self.assertRaises(r.Stop):
            r.Route(book,"light").step("intake")
        self.assertEqual(book.report()["tokens"],90)
        self.assertIsNone(book.report()["pending"])
        self.assertTrue(book.report()["stop"])

    def test_paired_evidence(self):
        rows = [json.loads(line) for line in (HERE/"routes97.jsonl").read_text().splitlines()]
        self.assertEqual(len(rows),6)
        start = json.loads((HERE/"steps97.json").read_text())["tokens"]
        for i, arm in enumerate(("light","full")):
            boundary, local, live = rows[i*3:i*3+3]
            self.assertEqual(boundary["arm"],arm)
            self.assertEqual(boundary["blocked"],r.sequence(arm)[2])
            self.assertEqual(boundary["stop"],"subscription not verified")
            self.assertEqual(boundary["tokens"],180)
            self.assertIsNone(boundary["pending"])
            for data in (local,live):
                self.assertEqual(data["arm"],arm)
                self.assertEqual(data["live"],data is live)
                self.assertEqual(data["start"],start if data is live else 0)
                self.assertEqual(data["model"],r.MODEL)
                self.assertEqual(data["bound_each"],r.BOUND)
                self.assertEqual(data["tests"],dict(red=42,green=0))
                self.assertEqual(data["rollback"]["steps"],["gate_b","ci","ci","done","done"])
                self.assertEqual(data["rollback"]["writes"],["commit","push","request"])
                self.assertEqual([x["stage"] for x in data["stages"]],r.sequence(arm))
                tokens = 0
                for item in data["stages"]:
                    self.assertEqual(item["role"],r.TASKS[item["stage"]][0])
                    for phase in ("before","after"):
                        self.assertTrue(item[phase] and all(0<=v<90 for v in item[phase]))
                    inputs,cached,outputs = item["usage"]
                    self.assertTrue(0<=cached<=inputs<=r.BOUND and 0<outputs<=r.BOUND)
                    tokens += inputs+outputs
                self.assertEqual(data["route_tokens"],tokens)
                self.assertEqual(data["tokens"],tokens+data["start"])
                self.assertIsNone(data["pending"])
                self.assertIsNone(data["stop"])
            start = live["tokens"]
