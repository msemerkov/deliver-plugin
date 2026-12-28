"""Optional exhaustive check of every v1 position using the Python 2.8 labels."""
import collections
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from migration_contract import BACKUP, Legacy, PY, RUST, answer, store
from deliver_engine import core


class Positions(Legacy):
    def replay(self, binary, route, klass, order, index, label):
        self.write(route=route, spec_order=order, current_step=index,
                   current_step_name=label, **{"class": klass})
        code, result = answer(self, binary, self.wt, self.args)
        if code:
            self.assertEqual(store.STATE.read_bytes(), self.original)
            self.assertFalse(BACKUP.exists())
            return code, result
        state = store.load(store.STATE)
        self.assertEqual(BACKUP.read_bytes(), self.original)
        self.assertEqual(state.pop("flow_id"), result.pop("flow_id"))
        state["journal"][0].pop("at")
        progress = (self.data / "progress.json").read_bytes()
        for file in [BACKUP, self.data / "fingerprints.bin", self.data / "progress.json"]:
            file.unlink()
        return code, result, state, progress

    def test_positions(self):
        counts = collections.Counter()
        for route, classes in core.CLASSES.items():
            for order in ["code-first", "tests-first"]:
                for index, label in enumerate(core.labels(route, order), 1):
                    with self.subTest(route=route, order=order, index=index, label=label):
                        args = route, classes[0], order, index, label
                        expected = self.replay(PY, *args)
                        self.assertEqual(self.replay(RUST, *args), expected)
                        counts["rejected" if expected[0] else "accepted"] += 1
        self.assert_main_intact()
        print(dict(counts))


if __name__ == "__main__":
    unittest.main()
