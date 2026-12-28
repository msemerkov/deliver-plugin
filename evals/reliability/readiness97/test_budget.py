"""No model credentials, GitHub or external network."""
import tempfile
from pathlib import Path
import unittest

from budget97 import Ledger, Stop, MODEL, usage


class Budget(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "budget"
        self.book = Ledger.create(self.root, 40000)
        self.addCleanup(self.book.close)

    def start(self, key="a", pair=1, arm="light", inp=100, out=20):
        self.book.reserve(key, pair, arm, "reviewer", MODEL, "standard", inp, out)

    def test_usage(self):
        self.start()
        self.book.finish("a", "r", 80, 20, 10)
        self.book.finish("a", "r", 80, 20, 10)
        self.assertEqual(self.book.report()["tokens"], 90)
        self.assertEqual(self.book.report()["microcredits"], 22200)
        self.assertEqual(self.book.report()["usd_micros_reserved_ci_included"], 180888)
        with self.assertRaises(Stop):
            self.book.finish("a", "r", 81, 20, 10)

    def test_response_reused(self):
        self.start()
        self.book.finish("a", "r", 80, 20, 10)
        self.start("b")
        with self.assertRaises(Stop):
            self.book.finish("b", "r", 80, 20, 10)

    def test_pending_restart(self):
        self.start()
        self.book.close()
        with Ledger(self.root) as b:
            self.assertEqual(b.report()["pending"], "a")
            with self.assertRaises(Stop):
                b.reserve("b", 2, "full", "lead", MODEL, "standard", 100, 1)

    def test_lock(self):
        with self.assertRaises(BlockingIOError):
            Ledger(self.root)

    def test_lost(self):
        self.start()
        (self.root / "ledger.json").unlink()
        with self.assertRaises(Stop):
            self.book.check()
        self.book.close()
        with self.assertRaises(Stop):
            Ledger(self.root)
        with self.assertRaises(FileExistsError):
            Ledger.create(self.root, 40000)

    def test_bad_cache(self):
        self.start()
        with self.assertRaises(Stop):
            self.book.finish("a", "r", 80, 81, 10)
        with self.assertRaises(Stop):
            self.start("b")

    def test_overrun(self):
        self.start()
        with self.assertRaises(Stop):
            self.book.finish("a", "r", 101, 0, 10)
        self.assertEqual(self.book.report()["tokens"], 111)

    def test_unknown_tariff(self):
        with self.assertRaises(ValueError):
            Ledger.create(self.root.parent / "other", None)

    def test_tier(self):
        with self.assertRaises(Stop):
            self.book.reserve("b", 1, "full", "lead", MODEL, "priority", 1, 1)

    def test_usd_before_dispatch(self):
        for i in range(3):
            self.start(str(i), 1, "full", 1, 200000)
            self.book.finish(str(i), str(i), 1, 0, 200000)
        with self.assertRaisesRegex(Stop, "USD"):
            self.start("last", 1, "full", 1, 100000)

    def test_tokens(self):
        for i in range(4):
            self.start(str(i), 1, "light", 249999, 1)
            self.book.finish(str(i), str(i), 249999, 249999, 1)
        with self.assertRaisesRegex(Stop, "tokens"):
            self.start("last")

    def test_ci(self):
        self.book.ci(1, "job", 61)
        self.book.ci(1, "job", 61)
        self.assertEqual(self.book.report()["ci_minutes"], 2)
        with self.assertRaises(Stop):
            self.book.ci(1, "another", 20)

    def test_exact_token_stop(self):
        for pair in (1, 2):
            for arm, size in (("light",1000000), ("full",1500000), ("management",200000)):
                for index in range(0, size, 200000):
                    key = f"{pair}-{arm}-{index}"
                    n = min(size-index, 200000)
                    if pair == 2 and arm == "management":
                        with self.assertRaisesRegex(Stop, "block tokens"):
                            self.start(key, pair, arm, n-1, 1)
                        self.assertEqual(self.book.report()["tokens"], 5200000)
                        return
                    self.start(key, pair, arm, n-1, 1)
                    self.book.finish(key,key,n-1,n-1,1)

    def test_exact_dollar_stop(self):
        # $26.82 = 670500000 microcredits at 40000 micro-USD/credit, plus $0.18 CI.
        for i in range(3):
            self.start(str(i), 1, "full", 5, 199999)
            self.book.finish(str(i),str(i),5,0,199999)
        with self.assertRaisesRegex(Stop, "USD"):
            self.start("last",1,"full",5,70499)

    def test_restart_and_conflict(self):
        self.start()
        self.book.finish("a","r",80,20,10)
        self.book.close()
        with Ledger(self.root) as b:
            self.assertEqual(b.report()["tokens"],90)
            (self.root / "ledger.json").write_text("broken")
            with self.assertRaises(Stop):
                b.check()

    def test_subscription(self):
        import time
        now = time.time()
        limits = dict(plan_type="prolite", limit_id="codex", ordinary=True, reached=False, spending_blocked=False, credits=dict(has_credits=False, unlimited=False),
                      primary=dict(used_percent=4, resets_at=int(now)+3600))
        for i, observation in enumerate([
                (limits, now, True), (limits, now, False), (limits, now-61, True),
                (dict(limits, secondary=dict(used_percent=90,resets_at=int(now)+3600)),now,True),
                (dict(limits,credits=dict(has_credits=True, unlimited=False)),now,True), None]):
            with Ledger.create(self.root.parent / str(i), "subscription",
                               quota=lambda: (*observation, "offline")) as b:
                args = ("a",1,"light","lead",MODEL,"standard",100,1)
                if i:
                    with self.assertRaises(Stop):
                        b.reserve(*args)
                else:
                    b.reserve(*args)
                    b.finish("a","r",90,70,1)
                    self.assertEqual(b.report()["usd_micros_reserved_ci_included"],180000)
                    self.assertEqual(b.report()["microcredits"],5700)

    def test_ci_timeout(self):
        with self.assertRaisesRegex(Stop, "CI timeout"):
            self.book.ci(1,"job",901)
        self.assertEqual(self.book.report()["ci_minutes"],16)

    def test_accounting_child_and_parent(self):
        self.start()
        self.book.finish("a","r1",80,20,10)
        self.book.reserve("b",1,"light","lead",MODEL,"standard",100,20)
        self.book.finish("b","r2",80,20,10)
        self.assertEqual(self.book.report()["tokens"],180)
        with self.assertRaises(Stop):
            self.start("a")

    def test_unknown_output(self):
        with self.assertRaises(Stop):
            self.start(out=None)

    def test_non_billable_and_cache_split(self):
        self.assertEqual(usage(1000000,0,0),200000000)
        self.assertEqual(usage(1000000,1000000,0),10000000)
        self.assertEqual(usage(0,0,1000000),1000000000)
        for value in (True, -1, 0.1, None):
            with self.assertRaises(ValueError):
                usage(value,0,0)


class Evidence(unittest.TestCase):
    def test_cli_observations(self):
        import json
        actual = list(map(json.loads, Path(__file__).with_name("budget97.jsonl").read_text().splitlines()))
        expected = [dict(arm=arm, case=case, fixture_calls=int(case in ("ok","lost","second")), stopped=case!="ok")
                    for arm in ("light","full") for case in ("ok","stop","second","tokens","usd","lost")]
        self.assertEqual(actual, expected)
