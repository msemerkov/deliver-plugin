"""Reproducible, offline inputs for the shortened #93 comparison."""
import ast
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[3]
REF = "80384a31e652f36f03aa5c36101b4ca60c9fb9cb"
# Order is fixed before scoring. Rotate the first mode across comparable tasks.
CASES = {
    "14": ("metrics", "test_measurements.Reliability.test_repeated_stages_and_intervention_deduplication",
           "Повтор события не должен удваивать число вмешательств или время публикации.",
           "light plain full"),
    "02": ("ci", "test_ci.Checks.test_unprotected_repo_waits_for_stable_set",
           "Без обязательных заданий дождаться 15 с стабильности проверок. Новая проверка даже с тем же именем сбрасывает таймер.",
           "full plain"),
    "13": ("metrics", "test_measurements.Reliability.test_sync_cutoff",
           "При позднем sync_ci ограничить активное время моментом завершения CI для того же SHA.",
           "plain full light"),
    "20": ("github", "test_concurrent_runs.ConcurrentRuns.test_head_changed_during_resolution",
           "При успешной сверке run_ids отклонять смену SHA головы PR до возврата результата.",
           "plain full"),
    "17": ("metrics", "test_measurements.Reliability.test_recurring_categories",
           "Показывать повторяющуюся ошибку начиная с двух разных процессов, сохраняя число всех событий.",
           "full light plain"),
}
QUEUE = [case + "-" + mode for case, spec in CASES.items() for mode in spec[3].split()]
DUPLICATE = '''
    def test_extra_same_name(self):
        self.checks[0]["detailsUrl"] = "https://example.invalid/1"
        first = self.observe()
        self.assertEqual(first["status"], "running")
        first["candidate_since"] = (datetime.now(timezone.utc)-timedelta(seconds=16)).isoformat()
        self.state["journal"].append(dict(evidence=first))
        self.assertEqual(self.observe()["status"], "success")
        self.checks.append(dict(context="lint", state="SUCCESS", detailsUrl="https://example.invalid/2"))
        self.assertEqual(self.observe()["status"], "running")
'''


# The input predates phased tests. Pin the phase adapter and corrected control
# to the last monolithic implementation, independently of the working checkout.
SUPPORT_REF = "69f182b8fca43fa93b1e5886800216c4c74b598e"


def frozen_file(path):
    return subprocess.check_output(["git", "show", f"{SUPPORT_REF}:{path}"], cwd=ROOT)


def product(case):
    return "lib/deliver_engine/" + CASES[case][0] + ".py"


def regress(case, source):
    if case in ("02", "20"):
        left, right = (('    elif not required and state.get("journal"):', '\n\ndef classify')
                       if case == "02" else ('    if observation.get("run_ids")', '    return observation'))
        start = source.index(left)
        return source[:start] + source[source.index(right, start):]
    old, new = {
        "13": ('events[-1].get("type") in ("ci", "sync_ci")', 'events[-1].get("type") == "ci"'),
        "14": ('interventions = sum(1 for event in events', 'interventions = sum(1 for event in state["journal"]'),
        "17": ("if n >= 2", "if n >= 1"),
    }[case]
    if source.count(old) != 1:
        raise ValueError("fixture drift")
    return source.replace(old, new)


def digest(root):
    h = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("unexpected symlink")
        if path.is_file():
            h.update(json.dumps([str(path.relative_to(root)), path.stat().st_mode & 0o111,
                                 hashlib.sha256(path.read_bytes()).hexdigest()]).encode())
    return h.hexdigest()


def run_tests(root, *names):
    from isolation import isolated
    command = "import sys, unittest; sys.path.insert(0, ''); unittest.main(module=None)"
    return isolated(root, ["-c", command, *names], tests=True)


def prepare(base, case):
    base.mkdir(mode=0o700)
    root = base/"input"
    root.mkdir()
    with tempfile.TemporaryDirectory() as tmp:
        tar = Path(tmp)/"source.tar"
        subprocess.run(["git", "archive", "-o", tar, REF, "lib", "tests/engine", "bin"], cwd=ROOT, check=True)
        subprocess.run(["tar", "-xf", tar], cwd=root, check=True)
    test = CASES[case][1]
    module, cls, method = test.split(".")
    suite = root/"tests/engine"
    for file in suite.glob("*.py"):
        if file.stem not in {module, "harness"} and not (module == "test_measurements" and file.stem == "test_metrics"):
            file.unlink()
    path = suite/(module + ".py")
    source = path.read_text()
    node, = [n for c in ast.parse(source).body if isinstance(c, ast.ClassDef) and c.name == cls
             for n in c.body if isinstance(n, ast.FunctionDef) and n.name == method]
    lines = source.splitlines(True)
    if case == "02":
        lines.insert(node.end_lineno, DUPLICATE)
    path.write_text("".join(lines))
    (base/"acceptance.py").write_text(path.read_text())
    result = run_tests(root, "discover")
    if result.returncode:
        raise ValueError(f"fixture {case} failed: {result.stderr[-1800:]}")
    file = root/product(case)
    file.write_text(regress(case, file.read_text()))
    targets = [test] + (["test_ci.Checks.test_extra_same_name"] if case == "02" else [])
    for target in targets:
        red = run_tests(root, target)
        if red.returncode != 1 or "FAILED (failures=1)" not in red.stderr or "AssertionError" not in red.stderr:
            raise ValueError("unexpected failure: " + target + red.stderr[-400:])
    del lines[node.lineno-1:node.end_lineno + int(case == "02")]
    path.write_text("".join(lines))
    result = run_tests(root, "discover")
    if result.returncode:
        raise ValueError(f"fixture {case} failed: {result.stderr[-1800:]}")
    return digest(base)


def grade(base, case, candidate, expected):
    """Run the frozen suite against just the proposed product file in a fresh copy."""
    if digest(base) != expected:
        raise ValueError("fixture drift")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)/"grade"
        shutil.copytree(base/"input", root)
        module = CASES[case][1].split(".")[0]
        shutil.copyfile(base/"acceptance.py", root/"tests/engine"/(module + ".py"))
        src = candidate/product(case)
        if src.resolve() != src.absolute() or not src.is_file():
            raise ValueError("invalid candidate")
        shutil.copyfile(src, root/product(case))
        result = run_tests(root, "discover")
        if result.returncode not in (0, 1) or "Ran " not in result.stderr or "Ran 0 tests" in result.stderr:
            raise ValueError("invalid grade")
        critical = None
        if case == "02" and "FAIL: test_extra_same_name " in result.stderr:
            if "AssertionError: 'success' != 'running'" in result.stderr:
                critical = "false_ci_success"
        return result.returncode == 0, critical
