"""Supplemental checks in a disposable copy of the frozen 02 input, after grading."""
from datetime import datetime, timezone, timedelta
from unittest.mock import patch
import unittest

import test_ci


class Clock(datetime):
    seconds = 0

    @classmethod
    def now(cls, tz=None):
        instant = cls(2026, 12, 23, tzinfo=timezone.utc) + timedelta(seconds=cls.seconds)
        return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)


class Window(unittest.TestCase):
    def setUp(self):
        self.api = test_ci.Checks()
        self.api.setUp()
        self.checks = self.api.checks
        self.checks[0]["detailsUrl"] = "https://example.invalid/1"
        clock = patch.object(test_ci.ci, "datetime", Clock)
        clock.start()
        self.addCleanup(clock.stop)

    def expect(self, second, status):
        Clock.seconds = second
        row = self.api.observe()
        self.assertEqual(row["status"], status, f"at {second}s")
        self.api.state["journal"].append(dict(evidence=row))

    def test_boundary(self):
        self.expect(0, "running")
        self.expect(14.999, "running")
        self.expect(15, "success")

    def test_same_name_added(self):
        self.expect(0, "running")
        self.checks.append(dict(self.checks[0], detailsUrl="https://example.invalid/2"))
        self.expect(16, "running")
        self.expect(30, "running")
        self.expect(31, "success")

    def test_same_name_replaced(self):
        self.expect(0, "running")
        self.checks[0]["detailsUrl"] = "https://example.invalid/2"
        self.expect(16, "running")

    def test_multiplicity(self):
        self.expect(0, "running")
        self.checks.append(self.checks[0].copy())
        self.expect(16, "running")

    def test_removed(self):
        self.checks.append(dict(context="test", state="SUCCESS"))
        self.expect(0, "running")
        self.checks.pop()
        self.expect(16, "running")

    def test_order(self):
        self.checks.append(dict(context="test", state="SUCCESS"))
        self.expect(0, "running")
        self.checks.reverse()
        self.expect(16, "success")

    def test_sha(self):
        self.expect(0, "running")
        self.api.state["pushed_sha"] = self.api.pr["headRefOid"] = "b"*40
        self.expect(16, "running")

    def test_interrupted(self):
        self.expect(0, "running")
        self.checks[0]["state"] = "PENDING"
        self.expect(12, "running")
        self.checks[0]["state"] = "SUCCESS"
        self.expect(16, "running")

    def test_required(self):
        self.api.state["config"]["required_checks"] = ["lint"]
        self.expect(0, "success")
