"""Independent checks for case 13. Run in a clean fixture with only metrics.py replaced."""
from copy import deepcopy
import unittest


class Cutoff(unittest.TestCase):
    def check_time(self, ci, *, kind="sync_ci", step="done", published=True,
                   completed="2026-01-01T10:01:20Z", status="success", sha="a"*40):
        from test_metrics import metrics, sample
        state = sample("late", 5, "ci")
        state.update(step=step, pushed_sha="a"*40, revision=4)
        if published:
            state["journal"][-1]["type"] = "published"
        evidence = dict(sha=sha, status=status)
        if completed:
            evidence["completed_at"] = completed
        state["journal"].append(dict(event_id="4", type=kind, next_step=step,
                                     at="2026-01-01T10:01:30Z", evidence=evidence))
        original = deepcopy(state)
        row = metrics.project(state)
        self.assertEqual((row["stage_seconds"].get("ci", 0), row["seconds"]), (ci, ci+5))
        self.assertEqual(state, original)

    def test_late(self):
        self.check_time(15)

    def test_ordinary_ci(self):
        self.check_time(15, kind="ci")

    def test_other_sha(self):
        self.check_time(25, sha="b"*40)

    def test_not_done(self):
        self.check_time(25, step="ci")

    def test_failed(self):
        self.check_time(25, status="failed")

    def test_unknown_completion(self):
        self.check_time(25, completed=None)

    def test_missing_publication(self):
        self.check_time(25, published=False)

    def test_before_publication(self):
        self.check_time(25, completed="2026-01-01T10:01:04Z")

    def test_at_publication(self):
        self.check_time(0, completed="2026-01-01T10:01:05Z")

    def test_after_observation(self):
        self.check_time(25, completed="2026-01-01T10:01:31Z")

    def test_other_event(self):
        self.check_time(25, kind="resume")


if __name__ == "__main__":
    # Run from experiment93. Only copy the candidate module into the shared input.
    import shutil
    import sys
    import tempfile
    from pathlib import Path
    from fixtures import product, run_tests

    base, candidate = map(Path, sys.argv[1:])
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)/"copy"
        shutil.copytree(base/"13/input", root)
        shutil.copyfile(candidate/product("13"), root/product("13"))
        shutil.copyfile(__file__, root/"tests/engine/checks13.py")
        result = run_tests(root, "checks13.Cutoff")
        print(result.stderr)
        sys.exit(result.returncode)
