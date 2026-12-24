"""Offline checks for paired costs and token reconciliation."""
import unittest

from compare13 import compare


class PairedCosts(unittest.TestCase):
    def setUp(self):
        def role(n):
            return dict(new=n, cached=2*n, output=n, total=4*n, ms=10*n)
        self.report=dict(tokens=48, variants={
            "A": dict(roles={"S":role(8), "V":role(2)}, tokens=40, cli_ms=100),
            "D": dict(roles={"S":role(1)}),
            "E": dict(roles={"V":role(1)}, verdict="NO_OBJECTIONS"),
        })

    def test_partial_spec_and_review_only(self):
        result=compare(self.report)
        self.assertEqual(result["pairs"]["E"],dict(
            roles="V", control=[8,20], trial=[4,10], change_pct=[-50,-50]))
        self.assertEqual(result["pairs"]["D"]["change_pct"],[-87.5,-87.5])
        self.assertNotIn("overall_change_pct",result["pairs"]["D"])
        self.assertEqual(result["totals"],dict(new=12,cached=24,output=12,ms=120))

    def test_missing_cached_tokens(self):
        self.report["tokens"]-=24
        with self.assertRaisesRegex(ValueError,"unreconciled"):
            compare(self.report)
