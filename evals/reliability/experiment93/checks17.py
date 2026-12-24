"""Additional offline checks and controlled changes to the reference for case 17."""
from pathlib import Path
import tempfile
import unittest


class Recurrence(unittest.TestCase):
    def check(self, flows, totals, repeated):
        from test_metrics import metrics, sample
        with tempfile.TemporaryDirectory() as tmp:
            for name, kinds in flows:
                state = sample(name)
                for i, kind in enumerate(kinds, 4):
                    state["journal"].append(dict(event_id=str(i), type="ci", next_step="done",
                        at="2026-01-01T10:02:00Z", evidence=dict(status="failed", failure_kind=kind)))
                metrics.record(state, Path(tmp))
            row, = metrics.report(Path(tmp))
            self.assertEqual(row["failure_counts"], totals)
            self.assertEqual(row["recurring_failures"], repeated)

    def test_clean(self):
        self.check([("a", [])], {}, {})

    def test_one(self):
        self.check([("a", ["code"])], {"ci_code": 1}, {})

    def test_many_one_flow(self):
        self.check([("a", ["code"]*4), ("b", [])], {"ci_code": 4}, {})

    def test_rewrite(self):
        self.check([("a", ["code"]), ("a", ["code"]*2)], {"ci_code": 2}, {})

    def test_two(self):
        self.check([("a", ["code"]), ("b", ["code"])],
                   {"ci_code": 2}, {"ci_code": dict(flows=2, events=2)})

    def test_asymmetric(self):
        self.check([("a", ["code"]*3), ("b", ["code"]*2)],
                   {"ci_code": 5}, {"ci_code": dict(flows=2, events=5)})

    def test_three(self):
        self.check([(k, ["code"]*2) for k in "abc"],
                   {"ci_code": 6}, {"ci_code": dict(flows=3, events=6)})

    def test_different(self):
        self.check([("a", ["code"]), ("b", ["flaky"])], {"ci_code": 1, "ci_flaky": 1}, {})

    def test_mixed(self):
        self.check([("a", ["code", "flaky"]), ("b", ["code"]), ("c", ["flaky", "infrastructure"])],
                   {"ci_code": 2, "ci_flaky": 2, "ci_infrastructure": 1},
                   {"ci_code": dict(flows=2, events=2), "ci_flaky": dict(flows=2, events=2)})


if __name__ == "__main__":
    import shutil
    import subprocess
    import sys
    from fixtures import REF, product, run_tests

    base, candidate = map(Path, sys.argv[1:])
    target = product("17")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)/"copy"
        shutil.copytree(base/"17/input", root)
        shutil.copyfile(candidate/target, root/target)
        shutil.copyfile(__file__, root/"tests/engine/checks17.py")
        result = run_tests(root, "checks17.Recurrence")
        print(result.stderr)
        result.check_returncode()
        shutil.copytree(candidate/"tests/engine", root/"tests/engine", dirs_exist_ok=True)
        reference = subprocess.check_output(["git", "show", REF+":"+target], text=True)
        for label, old, new in [
            ("control", "", ""),
            ("events threshold", "if n >= 2", "if totals[cause] >= 2"),
            ("exclude two", "if n >= 2", "if n > 2"),
            ("exclude three", "if n >= 2", "if n == 2"),
            ("lost repeats", "events=totals[cause]", "events=n"),
            ("lost singletons", "failure_counts=dict(totals)",
             "failure_counts={k:v for k,v in totals.items() if affected[k]>=2}"),
        ]:
            if old and reference.count(old) != 1:
                raise ValueError(old)
            (root/target).write_text(reference.replace(old, new))
            result = run_tests(root, "discover")
            if (label == "control" or result.returncode != 1
                    or "FAIL: " not in result.stderr or "ERROR: " in result.stderr):
                result.check_returncode()
            print(label, result.returncode, [s for s in result.stderr.splitlines() if s.startswith("Ran ")])
