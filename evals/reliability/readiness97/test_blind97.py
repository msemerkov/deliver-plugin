from copy import deepcopy
import unittest

import blind97
import model_fixture97
import prepare97
import score97


def answers(packets, labels):
    return [blind97.answer(p, deepcopy(labels)) for p in packets]


class Blind(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        files = {f"deliver_engine/{m}.py": prepare97.git(
            prepare97.ROOT, "show", f"{prepare97.BASE}:lib/deliver_engine/{m}.py").decode()
                 for m in ("metrics", "token_audit")}
        cls.originals = {}
        for key in score97.ORDER:
            path, code, test = model_fixture97.solution(files, key[0])
            cls.originals[key] = {path: code.encode(), f"test_{key[0]}.py": test.encode()}

    def setUp(self):
        self.claims = dict.fromkeys(score97.ORDER, ("C1", "C2", "C3"))
        self.round = blind97.Round(self.originals, self.claims)

    def test_blind_until_both_batches_are_frozen(self):
        packets = self.round.packets()
        self.assertEqual(len({p["case"] for p in packets}), 4)
        self.assertEqual(len({p["code"] for p in packets}), 2)
        for p in packets:
            self.assertEqual(set(p), {"case", "code", "phase", "binding"})
        with self.assertRaises(ValueError):
            self.round.reveal()
        first = answers(packets, {"D1": "MAJOR", "D2": "BLOCKER"})
        self.round.submit(first)
        first[0]["labels"].clear()
        with self.assertRaises(ValueError):
            self.round.reveal()
        second = self.round.packets()
        for p in second:
            self.assertEqual(p["defects"]["D2"], "BLOCKER")
            self.assertEqual(p["claims"], ["C1", "C2", "C3"])
        matches = answers(second, ["D1", None, "D1"])
        self.round.submit(matches)
        matches[0]["labels"][1] = "D2"
        result = self.round.reveal()
        self.assertTrue(result["synthetic_grading"])
        for arm in result["arms"].values():
            self.assertEqual(arm["missed_rate"], 0.5)
            self.assertEqual(arm["false_rate"], 1 / 3)
            self.assertEqual(arm["missed_blockers"], 2)
            self.assertIsNone(arm["incidents"])
        with self.assertRaises(ValueError):
            self.round.reveal()
        with self.assertRaises(ValueError):
            self.round.submit(matches)

    def test_snapshot_and_report_inputs(self):
        for path in self.originals[score97.ORDER[0]]:
            candidates = deepcopy(self.originals)
            candidates[score97.ORDER[0]][path] += b" "
            with self.assertRaises(ValueError):
                blind97.Round(candidates, self.claims)
        self.claims[score97.ORDER[0]] = ("pilot97/01-light",)
        with self.assertRaises(ValueError):
            blind97.Round(self.originals, self.claims)

    def test_wrong_case_missing_replay_and_prior_session(self):
        initial = self.round.packets()
        rows = answers(initial, {})
        other = blind97.Round(self.originals, self.claims)
        swapped = deepcopy(rows)
        swapped[0]["binding"] = swapped[1]["binding"]
        for bad in (swapped, rows[:-1], rows[:3] + rows[:1], answers(other.packets(), {}),
                    answers(initial, {"D1": "?"}), answers(initial, {"secret": "MAJOR"})):
            with self.assertRaises(ValueError):
                self.round.submit(bad)
            self.assertEqual(self.round.packets(), initial)
        self.round.submit(rows)
        with self.assertRaises(ValueError):
            self.round.submit(rows)

    def test_changed_display_or_defect_inventory(self):
        packets = self.round.packets()
        packets[0]["code"] += "# changed"
        with self.assertRaises(ValueError):
            self.round.submit(answers(packets, {}))
        self.round.submit(answers(self.round.packets(), {}))
        for key, value in (("claims", ["C3", "C2", "C1"]), ("defects", {"D1": "MAJOR"})):
            packets = self.round.packets()
            packets[-1][key] = value
            with self.assertRaises(ValueError):
                self.round.submit(answers(packets, [None] * 3))

    def test_every_claim_needs_a_disposition(self):
        self.round.submit(answers(self.round.packets(), {"D1": "MINOR"}))
        packets = self.round.packets()
        for bad in ([], [None], ["D2", None, None], [False, None, None]):
            with self.assertRaises(ValueError):
                self.round.submit(answers(packets, bad))
        self.round.submit(answers(packets, ["D1", "D1", "D1"]))
        self.assertEqual(self.round.reveal()["arms"]["light"]["missed_rate"], 0)

    def test_empty_denominators_remain_unknown(self):
        trial = blind97.Round(self.originals, dict.fromkeys(score97.ORDER, ()))
        trial.submit(answers(trial.packets(), {}))
        trial.submit(answers(trial.packets(), []))
        data = trial.reveal()["arms"]["full"]
        self.assertIsNone(data["missed_rate"])
        self.assertIsNone(data["false_rate"])
