"""Offline regression and snapshot checks. No access to session logs required."""
import unittest
from audit import HERE, no_findings, paired, read


class Audit(unittest.TestCase):
    def test_overlap_and_false_objection(self):
        self.assertEqual(paired(["a", "a", "z"], ["a", "b"], ["a", "b", "c"]),
                         dict(first=1, second=2, duplicate=1, added=1, missed_first=2,
                              missed_pair=1, false_first=1, false_second=0))

    def test_unclassified_issues_block_replay(self):
        with self.assertRaises(ValueError):
            no_findings(dict(verdict="NO_OBJECTIONS", issues=[{"severity": "MINOR"}]))
        with self.assertRaises(ValueError):
            no_findings(dict(verdict="NO_OBJECTIONS", issues=[], deviations=["changed"]))

    def test_archived_pair_is_one_shared_miss(self):
        data = read(HERE/"observations.json")
        self.assertEqual(data["pair24"]["missed_pair"], 1)
        self.assertEqual(data["pair24"]["added"], 0)
        self.assertEqual(sum(r["duplicate"] for r in data["sample42"]), 5)
        self.assertEqual(sum(r["added"] for r in data["sample42"]), 0)

    def test_spec_review_not_second_code_reviewer(self):
        rows = [r for r in read(HERE/"observations.json")["reviews"] if r["source"] == "series26"]
        code = [r for r in rows if r["role"] == "correctness-reviewer"]
        self.assertEqual(len(code), 7)
        self.assertEqual(len({r["task"] for r in code}), 7)
        self.assertEqual(sum(r["tokens"] for r in code), 722532)
        self.assertEqual(sum(r["ms"] for r in code), 178968)
        self.assertEqual(sum(r["tokens"] for r in rows), 822949)
        self.assertFalse(any(r["role"] == "code-reviewer" for r in rows))
        self.assertTrue(all(r["tokens_per_unique_confirmed"] is None for r in rows))


if __name__ == "__main__":
    unittest.main()
