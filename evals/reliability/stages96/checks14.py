"""Private offline acceptance of first-occurrence semantics."""
from copy import deepcopy
import unittest
from test_metrics import metrics, sample


class Duplicate(unittest.TestCase):
    def measure(self, first, later, count, distinct=False):
        state=sample("flow")
        journal=state["journal"]
        event=dict(event_id="x", next_step="publish", at="2026-01-01T10:01:04Z", **first)
        journal.insert(2,event)
        if distinct:
            journal.insert(3,dict(event,event_id="y"))
        journal.insert(-1,dict(event_id="middle",next_step="publish",at="2026-01-01T10:01:07Z"))
        journal.insert(-1,dict(event, **later))
        journal.append(dict(event, **later))
        before=deepcopy(state)
        row=metrics.project(state)
        self.assertEqual(row["recorded_interventions"],count)
        self.assertEqual(row["seconds"],10)
        self.assertEqual(row["stage_seconds"],dict(gate_b=60,publish=10))
        self.assertEqual(row["updated"],"2026-01-01T10:01:10+00:00")
        self.assertEqual(state,before)

    def test_operator(self):
        self.measure(dict(type="published",source="operator"),{},1)

    def test_conflict_remove(self):
        self.measure(dict(type="published",source="operator"),dict(source="engine"),1)

    def test_conflict_add(self):
        self.measure(dict(evidence={}),dict(evidence={"intervention":True}),0)

    def test_evidence(self):
        self.measure(dict(evidence={"intervention":True}),{},1)

    def test_distinct_and_both_signals(self):
        self.measure(dict(type="published",source="operator",evidence={"intervention":True}),{},2,True)

    def test_malformed(self):
        self.measure(dict(evidence=None),dict(evidence=[]),0)
