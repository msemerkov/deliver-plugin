"""Regression cases for premature termination and missing checks in pilot 97."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import block97
import prepare97
import runner97
import suite97
from test_prepare97 import solution


def body(code):
    return f"""import unittest
class Regression(unittest.TestCase):
    def test_total_type(self):
        {code}
if __name__ == "__main__":
    unittest.main()
""".encode()


@unittest.skipUnless(sys.platform == "darwin","requires sandbox-exec")
class Completion(unittest.TestCase):
    def run_target(self, value):
        target = (prepare97.SOURCE/"target.py").read_bytes()
        return runner97.run((("target.py",target),("test_01.py",value)),"target.py")

    def test_no_early_red_or_green(self):
        for code in (b"raise SystemExit(42)",b"raise SystemExit(0)",b"import os; os._exit(42)",
                     b"import os; os._exit(0)",body("import os; os._exit(42)"),body("import os; os._exit(0)")):
            with self.subTest(code=code[:40]), self.assertRaises(RuntimeError):
                self.run_target(code)

    def test_unverified_helper(self):
        with self.assertRaisesRegex(ValueError, "unverified target helper"):
            runner97.run((("target.py", b"raise SystemExit(42)"),), "target.py")

    def test_actual_target(self):
        self.assertEqual(self.run_target(body("self.fail('failed')")),42)
        self.assertEqual(self.run_target(body("self.assertTrue(True)")),0)
        for code in ("self.skipTest('not executed')","raise SystemExit(42)","raise ValueError"):
            with self.subTest(code=code), self.assertRaises(RuntimeError):
                self.run_target(body(code))

    def test_full_suite_must_run_target(self):
        for value in (b"pass",b"raise SystemExit(0)",b"import os; os._exit(0)",
                      b"import os; os.write(1, b'green'); os._exit(0)",
                      body("pass").replace(b"test_total_type",b"test_other"),
                      body("self.skipTest('missing')"),body("pass").replace(b"unittest.main()",b"pass")):
            with self.subTest(value=value[:45]), self.assertRaises(RuntimeError):
                runner97.run((("test_01.py",value),),"test_01.py")

    def test_extra_test_failure(self):
        extra = body("pass").replace(b"if __name__",b"    def test_extra(self): self.fail()\nif __name__")
        self.assertEqual(self.run_target(extra),0)
        with self.assertRaises(RuntimeError):
            runner97.run((("test_01.py",extra),),"test_01.py")

    def test_false_green_writes_no_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            report = root/"report.xml"
            env = dict(DELIVER_TEST_PHASE="green", DELIVER_TEST_REPORT=str(report),
                       DELIVER_TEST_PATH="test_01.py", DELIVER_TEST_ID=suite97.target("01"))
            files = (("checks.py",b"raise SystemExit(0)"),("test_01.py",body("pass")))
            with patch.dict(os.environ,env), patch.object(suite97.batch97,"snapshot",return_value=files), \
                    self.assertRaises(RuntimeError):
                suite97.run("01")
            self.assertFalse(report.exists())

    def test_oracle_must_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            main, work = root/"main",root/"work"
            prepare97.install(main)
            prepare97.git(main,"worktree","add","-q","-b","local",work,"main")
            path, fixed = solution(work,"01")
            product = str(path.relative_to(work))
            for code in ("raise SystemExit(0)","import os; os._exit(0)"):
                path.write_text(code)
                with self.subTest(code=code), self.assertRaises(RuntimeError):
                    block97.acceptance(root,"01",product)
            path.write_text(fixed)
            block97.acceptance(root,"01",product)
