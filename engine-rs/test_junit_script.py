"""The project example must never report an unrelated failure as a RED."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from xml.etree import ElementTree

ADAPTER = Path(__file__).resolve().with_name("junit_script.py")


class ProjectReport(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.report = self.root / "result.xml"

    def invoke(self, source, flags="-IB"):
        (self.root / "test.py").write_text(source)
        return subprocess.run(
            [sys.executable, flags, ADAPTER, "test.py"],
            cwd=self.root, env=dict(os.environ, DELIVER_TEST_REPORT=str(self.report)),
            capture_output=True, timeout=10,
        )

    def test_outcome(self):
        for passed in (True, False):
            p = self.invoke(f'assert {passed}, "broken < & >"')
            self.assertEqual(p.returncode, int(not passed))
            case, = ElementTree.parse(self.report).getroot()
            self.assertEqual(case.attrib, dict(name="test.py", file="test.py"))
            if passed:
                self.assertEqual(len(case), 0)
            else:
                failure, = case
                self.assertEqual(failure.tag, "failure")
                self.assertEqual(failure.attrib, dict(type="AssertionError", message="broken < & >"))
            self.report.unlink()

    def test_unrelated_failures(self):
        for source in (
            'import missing_dependency_123\nassert False, "broken"',
            'assert False\nassert False, "broken"',
            'raise AssertionError("broken")\nassert True',
            'def f(): raise AssertionError("broken")\nassert f()',
            'raise AssertionError("broken"); assert True',
            'raise SystemExit(0)\nassert False, "broken"',
            'if False:\n    assert False, "broken"',
        ):
            with self.subTest(source=source):
                self.invoke(source)
                self.assertFalse(self.report.exists())
        self.assertNotEqual(self.invoke("assert False", "-IBO").returncode, 0)
        self.assertFalse(self.report.exists())

    def test_existing_report(self):
        self.report.write_text("unchanged")
        self.assertNotEqual(self.invoke("assert True").returncode, 0)
        self.assertEqual(self.report.read_text(), "unchanged")


if __name__ == "__main__":
    unittest.main()
