"""Controller helper, injected only into a temporary test copy."""
from pathlib import Path
import sys
import unittest

root = Path(__file__).resolve().parent
sys.path.insert(0, str(root))
pair, = (p.stem for p in root.glob("test_0?.py"))
method = {"test_01": "test_total_type", "test_02": "test_label_overflow"}[pair]
target = f"{pair}.Regression.{method}"
suite = unittest.defaultTestLoader.loadTestsFromName(target)
result = unittest.TestResult()
suite.run(result)
if result.testsRun != 1 or result.errors or result.skipped or result.expectedFailures or result.unexpectedSuccesses:
    raise SystemExit(1)
if len(result.failures) == 1 and result.failures[0][0].id() == target:
    raise SystemExit(42)
if not result.wasSuccessful():
    raise SystemExit(1)
