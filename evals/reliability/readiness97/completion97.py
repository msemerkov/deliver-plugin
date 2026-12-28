"""Executed via python -ISB -c inside the sandbox for the two fixed pilot tasks."""
import os
from pathlib import Path
import runpy
import sys
import unittest

expected = {
    "checks.py": {"Reports.test_partial_cache","Reports.test_invalid","Reports.test_annotations"},
    "test_01.py": {"Regression.test_total_type"},
    "test_02.py": {"Regression.test_label_overflow"},
}


def targeted(script):
    try:
        scope = runpy.run_path(script,run_name="__main__")
    except SystemExit as exc:
        # Only the frozen helper itself may translate a completed assertion failure into RED.
        tb = exc.__traceback__
        while tb.tb_next:
            tb = tb.tb_next
        if exc.code != 42 or Path(tb.tb_frame.f_code.co_filename).resolve() != Path(script).resolve():
            raise RuntimeError("premature target exit") from exc
        scope = tb.tb_frame.f_globals
        result = scope["result"]
        if (result.testsRun != 1 or len(result.failures) != 1
                or result.failures[0][0].id() != scope["target"] or result.errors
                or result.skipped or result.expectedFailures or result.unexpectedSuccesses):
            raise RuntimeError("unconfirmed assertion failure")
        return b"red"
    result = scope["result"]
    if result.testsRun != 1 or not result.wasSuccessful() or result.skipped or result.expectedFailures:
        raise RuntimeError("target did not pass")
    return b"green"


def full(script):
    original = unittest.main
    completed = []
    passed = []

    class Result(unittest.TextTestResult):
        def addSuccess(self, test):
            passed.append(test.id().removeprefix("__main__."))
            super().addSuccess(test)

    def main(*args, **kwargs):
        kwargs.update(testRunner=unittest.TextTestRunner(resultclass=Result),exit=False)
        program = original(*args, **kwargs)
        completed.append(program.result)
        return program

    unittest.main = main
    runpy.run_path(script,run_name="__main__")
    if len(completed) != 1:
        raise RuntimeError("expected one complete unittest invocation")
    result = completed[0]
    if (not result.wasSuccessful() or result.skipped or result.expectedFailures
            or result.testsRun != len(passed) or len(set(passed)) != len(passed)
            or not expected[script].issubset(passed)):
        raise RuntimeError("incomplete or unsuccessful suite")
    return b"green"


if __name__ == "__main__":
    # Keep normal test output out of the one-shot completion channel.
    channel = os.dup(1)
    os.dup2(2, 1)
    script = sys.argv[1]
    sys.argv = [script]
    if script == "target.py":
        outcome = targeted(script)
    elif script in expected:
        outcome = full(script)
    elif script == "oracle.py":
        runpy.run_path(script,run_name="__main__")
        outcome = b"green"
    else:
        raise RuntimeError("unknown script")
    os.write(channel,outcome)
    os.close(channel)
