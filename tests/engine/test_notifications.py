from datetime import datetime, timezone
from pathlib import Path
import os
from unittest.mock import patch

from harness import Sandbox
from deliver_engine import alerts


class Alerts(Sandbox):
    def setUp(self):
        super().setUp()
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.wt)
        (self.wt / ".agents/deliver").mkdir(parents=True)
        self.state = dict(mode="enforce", data_class="live", branch="fix/test", flow_id="demo",
                          worktree=str(self.wt), step="ci", revision=2, config={}, version=2,
                          journal=[dict(step="ci", reason="failed")], updated="2024-01-01T10:00:00Z")

    def test_one_notice_per_event(self):
        with patch.object(alerts.subprocess, "run") as run:
            alerts.notify(self.state)
            alerts.notify(self.state, error=True)
            self.state.update(step="done", revision=3)
            alerts.notify(self.state)
            alerts.notify(self.state)
            self.assertEqual([x.args[0][2] for x in run.call_args_list], ["engine-error", "completed"])
            self.state["config"]["notifications"] = False
            alerts.notify(self.state, error=True)
            self.assertEqual(run.call_count, 2)

    def test_watchdog(self):
        rows = [self.state, dict(self.state, step="gate_b"), dict(self.state, data_class="fixture"),
                dict(self.state, updated=datetime.now(timezone.utc).isoformat())]
        with patch("deliver_engine.diagnostics.status_all", return_value=dict(flows=rows, errors=[])), \
             patch.object(alerts.subprocess, "run") as run:
            first = alerts.scan(60)["stalled"]
            self.assertEqual(len(first), 1)
            self.assertTrue(first[0]["emitted"])
            self.assertFalse(alerts.scan(60)["stalled"][0]["emitted"])
            self.assertEqual(run.call_count, 1)
