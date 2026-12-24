"""Run frozen acceptance and visible regression tests independently of agent tests."""
import shutil
import sys
import tempfile
from pathlib import Path
from subprocess import run

from baseline import HERE, REFERENCE, tasks

sys.path.insert(0, str(HERE.parent/"experiment93"))
from isolation import isolated


def check(root, *names):
    command = "import sys, unittest; sys.path.insert(0, ''); unittest.main(module=None)"
    result = isolated(root, ["-c", command, *names], tests=True, plugin=True)
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    result.check_returncode()


def grade(case, candidate):
    row, = [r for r in tasks((HERE / "tasks.tsv").read_bytes()) if r["id"] == case]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        archive = root / "tests.tar"
        extra = ["hooks", "scripts", "skills", "agents", "schemas"] if case == "03" else []
        run(["git", "archive", "-o", archive, REFERENCE, "bin", "tests/engine", *extra],
            cwd=HERE.parents[2], check=True)
        run(["tar", "-xf", archive], cwd=root, check=True)
        ignore = shutil.ignore_patterns('__pycache__', '*.pyc')
        if (candidate/"lib").is_symlink():
            raise ValueError("redirected candidate")
        shutil.copytree(candidate / "lib", root / "lib", symlinks=True, ignore=ignore)
        names = [row["test"].split(".")[0]]
        if names == ["test_measurements"]:
            names.append("test_metrics")
        check(root, *names)
        if case == "03":
            # Isolated subprocesses ignore -B and can rewrite tracked bytecode.
            copy = root / "candidate"
            shutil.copytree(candidate, copy, symlinks=True,
                            ignore=shutil.ignore_patterns(".git", ".agents", "__pycache__", "*.pyc"))
            candidate = copy
        check(candidate, "discover")


if __name__ == "__main__":
    grade(sys.argv[1], Path(sys.argv[2]).resolve())
