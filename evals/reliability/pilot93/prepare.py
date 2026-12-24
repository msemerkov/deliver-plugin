"""Reconstruct three isolated regression tasks on the 2.4 dependency set."""
import ast
import shutil
import sys
import tempfile
from pathlib import Path
from subprocess import run

from baseline import HERE, REFERENCE, tasks

PLAN = {"13": ("plain", "light", "full"), "20": ("full", "plain"),
        "17": ("light", "full", "plain")}


def regress(root, case):
    path = root / "lib/deliver_engine" / ("publish.py" if case == "20" else "metrics.py")
    source = path.read_text()
    if case == "13":
        source = source.replace('in ("ci", "sync_ci")', '== "ci"')
    elif case == "17":
        source = source.replace("if n >= 2", "if n >= 1")
    else:
        start = source.index('        if observation.get("run_ids")')
        source = source[:start] + source[source.index("        return observation", start):]
    if source == path.read_text():
        raise ValueError(case)
    path.write_text(source)


def prepare(dest):
    dest.mkdir()
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "base.tar"
        run(["git", "archive", "-o", archive, REFERENCE, "lib", "tests/engine", "bin"],
            cwd=HERE.parents[2], check=True)
        for row in tasks((HERE / "tasks.tsv").read_bytes()):
            case = row["id"]
            if case not in PLAN:
                continue
            root = Path(tmp) / case
            root.mkdir()
            run(["tar", "-xf", archive], cwd=root, check=True)
            test = row["test"]
            module, cls, method = test.split(".")
            suite = root / "tests/engine"
            check = [sys.executable, "-B", "-m", "unittest", test]
            run(check, cwd=suite, check=True)
            regress(root, case)
            red = run(check, cwd=suite, capture_output=True, text=True)
            if red.returncode != 1 or "FAILED (failures=1)" not in red.stderr:
                raise RuntimeError(red.stderr)
            print(case, red.stderr.split("AssertionError: ")[-1].splitlines()[0])
            keep = {"harness", module}
            if case != "20":
                keep.add("test_metrics")
            for file in suite.glob("*.py"):
                if file.stem not in keep:
                    file.unlink()
            file = suite / (module + ".py")
            lines = file.read_text().splitlines(True)
            node, = [n for n in ast.walk(ast.parse(file.read_text()))
                     if isinstance(n, ast.FunctionDef) and n.name == method]
            del lines[node.lineno-1:node.end_lineno]
            file.write_text("".join(lines))
            run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests/engine"],
                cwd=root, check=True)
            for mode in PLAN[case]:
                target = dest / (case + "-" + mode)
                shutil.copytree(root, target)
                run(["git", "init", "-q", "-b", "main"], cwd=target, check=True)
                run(["git", "add", "."], cwd=target, check=True)
                run(["git", "-c", "user.name=Pilot", "-c", "user.email=pilot@example.org",
                     "commit", "-qm", "Initial fixture"], cwd=target, check=True)


if __name__ == "__main__":
    prepare(Path(sys.argv[1]).resolve())
