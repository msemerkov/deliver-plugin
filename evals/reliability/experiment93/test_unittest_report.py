"""Exercise the experiment runner and the real Deliver evidence reader together."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[3]/"lib"))
from deliver_engine import regression


class Report(unittest.TestCase):
    def check(self, body, code, *, red=False, green=False, extra="", module=""):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source = "tests/engine/test_example.py"
            path = root/source
            path.parent.mkdir(parents=True)
            path.write_text("import unittest\nclass Sample(unittest.TestCase):\n    def test_target(self):\n"
                            + textwrap.indent(textwrap.dedent(body), "        ") + "\n"
                            + textwrap.indent(textwrap.dedent(extra), "    ") + textwrap.dedent(module))
            report = root/"result.xml"
            cmd = [sys.executable, "-B", Path(__file__).resolve().with_name("unittest_report.py")]
            result = subprocess.run(cmd, cwd=root, env=dict(os.environ, DELIVER_TEST_REPORT=str(report)),
                                    text=True, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, code, result.stderr)
            if code == 2:
                self.assertFalse(report.exists())
                return
            self.assertTrue(report.exists(), result.stderr)
            data = report.read_bytes()
            spec = dict(format="junit", id="test_example.Sample.test_target", path=source)
            cfg = dict(expected_failure="stable window required", regression=spec)
            self.assertEqual(regression.verified(cfg, root, data, True), red)
            self.assertEqual(regression.verified(cfg, root, data, False), green)
            cases = ET.fromstring(data).findall("testcase")
            self.assertEqual(len(cases), 2 if extra else 1)
            target, = [case for case in cases if case.get("name") == "test_target"]
            self.assertEqual(target.get("classname"), "test_example.Sample")
            self.assertEqual(target.get("file"), source)
            return target

    def test_subtest_assertion_and_green(self):
        body = """
            for value in [1, 2]:
                with self.subTest(value=value):
                    self.assertLess(value, 2, "stable window required")
        """
        case = self.check(body, 1, red=True)
        self.assertIn("value=2", case.findtext("system-out"))
        self.assertIsNone(self.check(body.replace("value, 2", "value, 3"), 0, green=True).find("failure"))

    def test_parameters_cannot_supply_marker(self):
        case = self.check("""
            with self.subTest("stable window required", label="a<&"):
                self.fail("different assertion")
        """, 1)
        self.assertIn("a<&", case.findtext("system-out"))

    def test_rejected_red_with_five_failing_subtests_elsewhere(self):
        case = self.check('self.fail("stable window required")', 1, extra="""
            def test_changes(self):
                for i in range(5):
                    with self.subTest(index=i):
                        self.fail("stable window required")
        """)
        self.assertEqual(case.find("failure").get("type"), "AssertionError")

    def test_multiple_failures_preserve_diagnostics(self):
        case = self.check("""
            for i in range(5):
                with self.subTest(index=i):
                    self.fail(f"problem {i}")
        """, 1)
        self.assertEqual(len(case.findall("failure")), 1)
        for i in range(5):
            self.assertIn(f"index={i}", case.findtext("system-out"))
            self.assertIn(f"problem {i}", case.findtext("system-out"))

    def test_error_dominates_assertion(self):
        case = self.check("""
            with self.subTest(value=1):
                self.fail("stable window required")
            with self.subTest(value=2):
                raise ValueError("bad data")
        """, 1)
        self.assertEqual(case.find("error").get("type"), "ValueError")
        self.assertIn("stable window required", case.findtext("system-out"))

    def test_skip_does_not_count_as_success(self):
        case = self.check("""
            for i in range(2):
                with self.subTest(index=i):
                    if i:
                        self.skipTest("not available")
        """, 0)
        self.assertIsNotNone(case.find("skipped"))

    def test_two_assertions_cannot_establish_red(self):
        case = self.check("""
            with self.subTest(value=1):
                self.fail("stable window required")
            with self.subTest(value=2):
                self.fail("different assertion")
        """, 1)
        self.assertEqual(case.find("failure").get("type"), "MultipleOutcomes")

    def test_setup_class_error_cannot_be_lost(self):
        self.check('self.fail("stable window required")', 2, module="""
            class Other(unittest.TestCase):
                @classmethod
                def setUpClass(cls):
                    raise RuntimeError("broken fixture")

                def test_other(self):
                    pass
        """)

    def test_teardown_error_invalidates_red(self):
        case = self.check("""
            self.addCleanup(lambda: 1/0)
            with self.subTest(value=1):
                self.fail("stable window required")
        """, 1)
        self.assertEqual(case.find("error").get("type"), "ZeroDivisionError")
